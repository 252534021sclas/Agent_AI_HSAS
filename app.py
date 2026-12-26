from flask import Flask, g, render_template, request, jsonify, session, redirect, url_for, send_file
from functools import wraps
from database.db_setup import initialize_database, seed_sample_data, ensure_default_login_users, get_db_connection
from agents.appointment_agent import *
from agents.inventory_agent import (
    predict_stock_needs, approve_restock, get_inventory_stats,
    add_inventory_item, update_stock_level, get_all_inventory,
    create_stock_transfer, get_expiry_alerts, get_inventory_overview,
    get_inventory_transactions, get_location_stock, get_reorder_requests,
    get_supplier_summary, get_usage_analytics, handle_inventory_chat_command,
    issue_medicine_from_prescription, check_stock_for_medicine, predict_inventory_demand,
    create_reorder_request
)
from agents.patient_flow_agent import (
    get_all_beds, get_patient_flow_stats, get_ward_summary,
    allocate_bed, discharge_patient, allocate_bed_ai,
    register_patient_entry, transition_patient_stage, call_next_patient,
    get_flow_entries, get_department_queue, get_flow_alerts, get_flow_timeline,
    get_patient_flow_dashboard, get_patient_flow_analytics,
    handle_patient_flow_chat_command, find_patient_flow
)
from agents.diagnostic_agent import *
from utils.email_sender import send_notification_email
from utils.gemini_chatbot import get_chatbot_response, get_simple_response
from agents.chat_agent import process_chat_message
from agents.role_chatbot import process_role_chat_message
from services.chatbot_engine import process_chatbot_message
from services.patient_chatbot_service import process_patient_chatbot_message
from agents.patient_features import (
    analyze_symptoms, create_notification, get_active_patient_context, get_notifications,
    mark_all_notifications_read, mark_notification_read, get_patient_summary,
    get_family_members, add_family_member, update_family_member, get_predictive_alerts,
    parse_datetime_preferences, get_available_doctors_for_datetime, normalize_department_text
)
from datetime import datetime, timedelta
import os
import re
import logging
import json
from uuid import uuid4

from services.chat_history_service import get_chat_history, save_chat_message, get_role_chat_history, save_role_chat_message
from services.table_formatter import attach_table_to_chat_payload
from services.pdf_service import generate_report_pdf
from services.report_service import get_patient_reports, get_report_by_id, report_file_exists
from services.lab_service import (
    analyze_diagnostic_insights,
    book_lab_slot,
    cancel_lab_slot,
    create_test_package,
    create_lab_request,
    enter_lab_result,
    get_critical_alerts,
    get_admin_lab_overview,
    get_lab_queue_summary,
    get_lab_request_history,
    get_lab_request_results,
    get_lab_staff_workload,
    get_lab_performance_metrics,
    get_low_stock_lab_items,
    get_patient_lab_status,
    get_patient_medical_history,
    get_result_trends,
    list_lab_requests,
    reopen_lab_report,
    reschedule_lab_slot,
    save_lab_test_results,
    update_lab_request_status,
)
from services.notification_service import (
    get_role_notifications,
    mark_all_role_notifications_read,
    mark_role_notification_read,
)
from services.audit_service import log_audit_event
from services.admin_service import (
    admin_update_appointment,
    create_department,
    delete_department,
    delete_user,
    get_admin_analytics,
    get_inventory_alerts as fetch_inventory_alerts,
    list_appointments_for_admin,
    list_department_stats,
    list_doctors_with_load,
    list_users,
    log_admin_action,
    search_patients_admin,
    update_department,
    update_doctor_shift,
    update_user_role,
    update_user_status,
)

app = Flask(__name__, static_folder='static')
from services import platform_access as access
from werkzeug.security import generate_password_hash
access.install(app)
from agents import appointment_ops
from agents.appointment_policy import eligible as eligible_visit
from services import appointment_api
appointment_api.install(app)
from services import appointment_dialog
def prepare_appointments():
    appointment_ops.prepare()
    appointment_dialog.setup()


if __name__ != '__main__':
    prepare_appointments()
logger = logging.getLogger(__name__)


def _audit_role_label(role: str) -> str:
    raw = (role or '').strip().lower()
    if raw in {'administrator', 'admin'}:
        return 'Admin'
    if raw == 'doctor':
        return 'Doctor'
    if raw == 'patient':
        return 'Patient'
    if raw in {'lab', 'lab assistant', 'lab_assistant'}:
        return 'Lab Assistant'
    return 'System'


def _map_audit_action(method: str, path: str, endpoint: str, status_code: int):
    m = (method or '').upper()
    p = (path or '').lower()
    ep = (endpoint or '').lower()
    if status_code >= 400:
        return None

    # Doctor actions
    if m == 'GET' and p.startswith('/api/doctor/patients'):
        return ('Viewed Assigned Patients', 'Patient')
    if m == 'GET' and p.startswith('/api/doctor/prescriptions'):
        return ('Viewed Prescription', 'Prescription')
    if m == 'POST' and p.startswith('/api/doctor/prescriptions'):
        return ('Created Prescription', 'Prescription')
    if m == 'PUT' and p.startswith('/api/doctor/prescriptions'):
        return ('Updated Prescription', 'Prescription')
    if m == 'POST' and p.startswith('/api/doctor/lab-request'):
        return ('Requested Lab Test', 'Lab')
    if m == 'GET' and p.startswith('/api/doctor/lab-reports'):
        return ('Viewed Lab Result', 'Lab')
    if m == 'PUT' and p.startswith('/api/doctor/lab-reports'):
        return ('Updated Lab Review', 'Lab')
    if m == 'PUT' and '/api/doctor/appointments/' in p and p.endswith('/status'):
        return ('Updated Consultation Status', 'Consultation')

    # Patient actions
    if m == 'POST' and p.startswith('/api/appointments/create'):
        return ('Booked Appointment', 'Appointment')
    if m == 'DELETE' and p.startswith('/api/appointments/'):
        return ('Cancelled Appointment', 'Appointment')
    if m == 'PUT' and '/api/appointments/' in p and p.endswith('/reschedule'):
        return ('Rescheduled Appointment', 'Appointment')
    if m == 'GET' and p.startswith('/report/download/'):
        return ('Downloaded Report', 'Report')
    if m == 'GET' and p.startswith('/api/patient/prescriptions'):
        return ('Viewed Prescription', 'Prescription')
    if m in {'PUT', 'PATCH', 'POST'} and p.startswith('/api/patient/profile'):
        return ('Updated Patient Details', 'Profile')

    # Lab assistant actions
    if m == 'POST' and '/api/lab/tests/' in p and p.endswith('/results'):
        return ('Uploaded Lab Report', 'Lab')
    if m == 'PUT' and '/api/lab/tests/' in p and p.endswith('/status'):
        return ('Updated Test Status', 'Lab')
    if m == 'POST' and '/api/lab/tests/' in p and p.endswith('/report-ready'):
        return ('Marked Report as Completed', 'Lab')
    if m == 'GET' and p.startswith('/api/lab/queue'):
        return ('Viewed Lab Queue', 'Lab')
    if m == 'POST' and p.startswith('/api/lab/tests/') and p.endswith('/insights'):
        return ('Generated PDF Report', 'Lab')

    # Admin actions
    if m == 'POST' and p.startswith('/api/admin/create-doctor'):
        return ('Added Doctor', 'Doctor Management')
    if m == 'POST' and p.startswith('/api/admin/users'):
        return ('Added User', 'User Management')
    if m == 'PUT' and '/api/admin/users/' in p and p.endswith('/status'):
        return ('Updated User Status', 'User Management')
    if m == 'PUT' and '/api/admin/users/' in p and p.endswith('/role'):
        return ('Updated User Role', 'User Management')
    if m == 'DELETE' and p.startswith('/api/admin/users/'):
        return ('Removed User', 'User Management')
    if m == 'PUT' and p.startswith('/api/admin/departments/'):
        return ('Updated Department', 'Department')
    if m == 'POST' and p.startswith('/api/inventory/approve'):
        return ('Placed Inventory Order', 'Inventory')
    if m == 'POST' and p.startswith('/api/inventory/add'):
        return ('Added Inventory Item', 'Inventory')
    if m == 'PUT' and '/api/inventory/' in p:
        return ('Updated Inventory Item', 'Inventory')
    if m == 'DELETE' and p.startswith('/api/inventory/'):
        return ('Deleted Inventory Item', 'Inventory')
    if m in {'POST', 'PUT', 'DELETE'} and p.startswith('/api/patient-flow/'):
        return ('Updated Patient Flow', 'Patient Flow')

    # Skip technical endpoints and unknowns.
    if '/api/' in p or ep.startswith('static'):
        return None
    return None

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

def role_required(*allowed_roles):
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if 'user' not in session:
                return redirect(url_for('login'))
            if session.get('role') not in allowed_roles:
                return jsonify({'success': False, 'message': 'Access denied'}), 403
            return f(*args, **kwargs)
        return decorated_function
    return decorator


def _get_current_patient():
    if session.get('role') != 'Patient':
        return None
    conn = get_db_connection()
    patient = conn.execute('SELECT * FROM patients WHERE user_id = ?', (session.get('user_id'),)).fetchone()
    conn.close()
    return patient


def _get_current_doctor():
    if session.get('role') != 'Doctor':
        return None
    conn = get_db_connection()
    doctor = conn.execute('SELECT * FROM doctors WHERE user_id = ?', (session.get('user_id'),)).fetchone()
    conn.close()
    return doctor


def _ensure_chat_session_id():
    sid = session.get('chat_session_id')
    if not sid:
        sid = f"chat-{session.get('user_id')}-{datetime.now().strftime('%Y%m%d')}-{uuid4().hex[:8]}"
        session['chat_session_id'] = sid
    return sid


def _ensure_role_chat_session_id():
    sid = session.get('role_chat_session_id')
    if not sid:
        sid = f"role-chat-{session.get('role')}-{session.get('user_id')}-{datetime.now().strftime('%Y%m%d')}-{uuid4().hex[:8]}"
        session['role_chat_session_id'] = sid
    return sid

@app.before_request
def update_last_active():
    if 'user_id' in session and request.endpoint!='revision':
        try:
            conn = get_db_connection()
            conn.execute('UPDATE users SET last_active = ? WHERE id = ?', 
                        (datetime.now().isoformat(sep=' '), session['user_id']))
            conn.commit()
            conn.close()
        except Exception:
            pass # Fail silently if DB not ready or other issue


@app.after_request
def audit_request_action(response):
    try:
        user_id = session.get('user_id')
        role = session.get('role')
        if not user_id or not role:
            return response
        path = (request.path or '').lower()
        method = (request.method or '').upper()
        if method == 'OPTIONS' or path.startswith('/static/'):
            return response
        if '/api/chat' in path or '/api/chatbot' in path or '/api/role-chatbot' in path or path.startswith('/chat/'):
            return response

        mapped = _map_audit_action(method, path, request.endpoint or '', response.status_code)
        if not mapped:
            return response
        action, module = mapped
        log_audit_event(
            user_id=user_id,
            role=_audit_role_label(role),
            user_name=(session.get('user_name') or session.get('full_name') or session.get('user')),
            action=action,
            module=module,
            description='',
        )
    except Exception:
        logger.exception('audit_request_action failed path=%s method=%s', request.path, request.method)
    return response

@app.route('/')
def landing():
    return render_template('index.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        return access.login()
    return render_template('login.html')

@app.route('/signup', methods=['GET', 'POST'])
def signup():
    if request.method == 'POST':
        data = request.get_json()
        username = data.get('username')
        password = data.get('password')
        email = data.get('email')
        role = 'Patient' # Strict restriction: Public signup is Patient only
        full_name = data.get('full_name')
        contact = data.get('contact')
        
        conn = get_db_connection()
        
        existing = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
        if existing:
            conn.close()
            return jsonify({'success': False, 'message': 'Username already exists'}), 400
        
        cursor = conn.execute('INSERT INTO users (username, password, email, role, full_name, contact) VALUES (?, ?, ?, ?, ?, ?)',
                    (username, generate_password_hash(password), email, role, full_name, contact))
        user_id = cursor.lastrowid
        
        patient_id_str = f"PATSELF{user_id:04d}"
        department_row = conn.execute('SELECT id, name FROM departments WHERE name = ?', ('General Medicine',)).fetchone()
        doctor_row = conn.execute('SELECT id FROM doctors WHERE department = ? ORDER BY id LIMIT 1', ('General Medicine',)).fetchone()
        dob = (datetime.now() - timedelta(days=25 * 365)).date().isoformat()
        conn.execute(
            '''
            INSERT INTO patients(
                patient_id, name, full_name, age, gender, blood_group, contact, phone, email,
                address, city, emergency_contact_name, emergency_contact_phone, date_of_birth,
                registration_date, symptoms, diagnosis_summary, assigned_doctor_id,
                assigned_department_id, department, status, user_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (
                patient_id_str, full_name, full_name, 25, 'Prefer not to say', 'O+',
                contact, contact, email, 'Self-registered patient address', 'Mumbai',
                full_name, contact, dob, datetime.now().date().isoformat(),
                'General consultation', 'New patient registration',
                doctor_row['id'], department_row['id'], department_row['name'], 'outpatient', user_id,
            ),
        )
        
        conn.commit()
        conn.close()
        
        return jsonify({'success': True, 'message': 'Registration successful'})
    
    return render_template('signup.html')

@app.route('/api/admin/create-doctor', methods=['POST'])
@login_required
@role_required('Administrator')
def create_doctor_account():
    data = request.get_json()
    username = data.get('username')
    password = data.get('password')
    email = data.get('email')
    full_name = data.get('full_name')
    department = data.get('department')
    license_number = data.get('license_number')
    specialization = data.get('specialization')
    
    conn = get_db_connection()
    try:
        department_row = conn.execute('SELECT id, name, extension FROM departments WHERE name = ?', (department,)).fetchone()
        if not department_row:
            raise ValueError('Department not found')
        cursor = conn.execute('INSERT INTO users (username, password, email, role, full_name, contact) VALUES (?, ?, ?, ?, ?, ?)',
                    (username, generate_password_hash(password), email, 'Doctor', full_name, 'Unknown'))
        user_id = cursor.lastrowid
        
        next_id = conn.execute('SELECT COALESCE(MAX(id), 0) + 1 FROM doctors').fetchone()[0]
        conn.execute(
            '''
            INSERT INTO doctors(
                doctor_id, name, full_name, gender, age, specialization, qualification,
                years_of_experience, phone, email, consultation_fee, shift_start, shift_end,
                availability_status, room_number, department_id, department, schedule,
                license_number, user_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (
                f'DOC{next_id:04d}', full_name, full_name, 'Prefer not to say', 35, specialization or department,
                'MBBS, MD', 8, f'9411{next_id:06d}', email, 700.0, '09:00', '15:00', 'Available',
                f'{department_row["extension"]}-N', department_row['id'], department_row['name'], '09:00-15:00',
                license_number or f'IMC-{30000 + next_id}', user_id,
            ),
        )
        
        conn.commit()
        log_admin_action(session.get('user_id'), 'DOCTOR_CREATED', 'doctors', next_id, f'{full_name} | {department}')
        return jsonify({'success': True, 'message': 'Doctor account created successfully'})
    except Exception as e:
        return access.fail('Unable to process request.', 500)
    finally:
        conn.close()

@app.route('/logout')
def logout():
    access.revoke()
    return redirect(url_for('login'))

@app.route('/dashboard')
@login_required
@role_required('Patient')
def dashboard():
    return render_template('dashboard.html', 
                         user_name=session.get('full_name'),
                         role=session.get('role'))

@app.route('/doctor-dashboard')
@login_required
@role_required('Doctor')
def doctor_dashboard():
    return render_template('doctor.html',
                         user_name=session.get('full_name'),
                         role=session.get('role'))

@app.route('/admin-dashboard')
@login_required
@role_required('Administrator')
def admin_dashboard():
    return render_template('admin.html',
                         user_name=session.get('full_name'),
                         role=session.get('role'))

@app.route('/lab-dashboard')
@login_required
@role_required('Lab', 'Administrator')
def lab_dashboard():
    return render_template('lab.html',
                         user_name=session.get('full_name'),
                         role=session.get('role'))

@app.route('/api/admin/create-lab', methods=['POST'])
@login_required
@role_required('Administrator')
def create_lab_account():
    data = request.get_json()
    username = data.get('username')
    password = data.get('password')
    email = data.get('email')
    full_name = data.get('full_name')
    
    conn = get_db_connection()
    try:
        cursor = conn.execute('INSERT INTO users (username, password, email, role, full_name, contact) VALUES (?, ?, ?, ?, ?, ?)',
                    (username, generate_password_hash(password), email, 'Lab', full_name, 'Unknown'))
        user_id = cursor.lastrowid
        next_id = conn.execute('SELECT COALESCE(MAX(id), 0) + 1 FROM lab_staff').fetchone()[0]
        conn.execute(
            '''
            INSERT INTO lab_staff(staff_code, full_name, phone, email, qualification, shift_start, shift_end, user_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (f'LAB{next_id:03d}', full_name, f'9222{next_id:06d}', email, 'B.Sc MLT', '09:00', '17:00', user_id),
        )
        conn.commit()
        log_admin_action(session.get('user_id'), 'LAB_STAFF_CREATED', 'lab_staff', next_id, full_name)
        return jsonify({'success': True, 'message': 'Lab account created successfully'})
    except Exception as e:
        return access.fail('Unable to process request.', 500)
    finally:
        conn.close()

@app.route('/appointment')
@login_required
def appointment_page():
    return render_template('appointment.html',
                         user_name=session.get('full_name'),
                         role=session.get('role'))

@app.route('/inventory')
@login_required
@role_required('Administrator', 'Inventory Staff')
def inventory_page():
    return render_template('inventory.html',
                         user_name=session.get('full_name'),
                         role=session.get('role'))

@app.route('/patient-flow')
@login_required
@role_required('Administrator', 'Receptionist', 'Doctor')
def patient_flow_page():
    return render_template('patient_flow.html',
                         user_name=session.get('full_name'),
                         role=session.get('role'))

@app.route('/diagnostics')
@login_required
def diagnostics_page():
    return render_template('diagnostic.html',
                         user_name=session.get('full_name'),
                         role=session.get('role'))

@app.route('/api/appointments', methods=['GET'])
@login_required
def get_appointments():
    role = session.get('role')
    user_id = session.get('user_id')
    appointments = [dict(a) for a in get_all_appointments(role=role, user_id=user_id)]
    if role=='Receptionist':
        for row in appointments:
            row.pop('reason_for_visit',None)
    return jsonify(appointments)

@app.route('/api/appointments/stats', methods=['GET'])
@login_required
def appointment_stats():
    role = session.get('role')
    user_id = session.get('user_id')
    stats = get_appointment_stats(role=role, user_id=user_id)
    return jsonify(stats)

@app.route('/api/appointments/create', methods=['POST'])
@login_required
def create_appointment_api():
    data = request.get_json(silent=True) or {}
    
    if session.get('role') == 'Patient':
        conn = get_db_connection()
        patient = conn.execute('SELECT id FROM patients WHERE user_id = ?', (session.get('user_id'),)).fetchone()
        conn.close()
        if patient:
            data['patient_id'] = patient['id']

    if session['role']=='Patient' and not data.get('doctor_id') and data.get('department_id'):
        if not patient or session.get('selected_family_member_id'):
            return access.fail()
        try:
            with appointment_api.atomic() as db:
                result = appointment_api.book(db,patient['id'],dict(
                    department=data['department_id'],delegate=data.get('delegate',False),
                    day=data.get('appointment_date'),time=data.get('appointment_time'),
                    flexible=data.get('flexible',False),key=data.get('key')))
            return jsonify(success=result['status']=='done',message=result['reason'],**result)
        except (TypeError,ValueError):
            return access.fail('Invalid appointment preferences.',400)

    if data.get('appointment_date') and 'T' in str(data['appointment_date']):
        data['appointment_date'] = str(data['appointment_date']).split('T')[0]
    if data.get('appointment_time'):
        time_value = str(data['appointment_time']).strip()
        if len(time_value) >= 5:
            data['appointment_time'] = time_value[:5]
    
    if not all(data.get(k) for k in ('patient_id','doctor_id','appointment_date','appointment_time')):
        return access.fail('Choose a patient, doctor, date and time.',400)
    if session['role']=='Patient' and not patient:
        return access.fail()
    if session['role']=='Doctor':
        doc=_get_current_doctor()
        if not doc or str(doc['id'])!=str(data['doctor_id']):
            return access.fail()
    result = create_appointment(
        data['patient_id'],
        data['doctor_id'],
        data['appointment_date'],
        data['appointment_time'],
        data.get('patient_name'),
        user_id=session.get('user_id')
    )
    
    if result.get('requires_email') and os.getenv('HSAS_DISABLE_EMAIL') != '1':
        delivery=send_notification_email(result)
        if not delivery['success']:
            result['message']='Appointment booked. Confirmation email unavailable.'
    for key in ('email_to','email_subject','email_body'):
        result.pop(key,None)
    if result.get('success') and session.get('role') == 'Patient':
        patient, family_member = get_active_patient_context(session)
        if patient:
            create_notification(
                patient['id'],
                'appointment',
                'Appointment booked',
                f"Appointment booked for {data['appointment_date']} at {data['appointment_time']}.",
                family_member_id=(family_member['id'] if family_member else None),
            )
    
    return jsonify(result)

@app.route('/api/appointments/slots', methods=['GET'])
@login_required
def appointment_slots_api():
    doctor_id = request.args.get('doctor_id', type=int)
    appointment_date = request.args.get('date', type=str)
    if not doctor_id or not appointment_date:
        return jsonify({'success': False, 'message': 'doctor_id and date are required'}), 400
    patient = _get_current_patient() if session['role']=='Patient' else None
    slots = find_available_slots(doctor_id, appointment_date,patient['id'] if patient else None)
    return jsonify({'success': True, 'slots': slots})

@app.route('/api/appointments/doctors', methods=['GET'])
@login_required
def get_doctors():
    doctors = get_doctors_list()
    if session['role']=='Doctor':
        doctor=_get_current_doctor()
        doctors=[d for d in doctors if doctor and d['id']==doctor['id']]
    return jsonify([dict(d) for d in doctors])

@app.route('/api/appointments/<int:appointment_id>', methods=['DELETE'])
@login_required
def delete_appointment(appointment_id):
    try:
        role = session.get('role')
        user_id = session.get('user_id')
        
        conn = get_db_connection()
        appointment = None
        
        if role == 'Patient':
            patient = conn.execute('SELECT id FROM patients WHERE user_id = ?', (user_id,)).fetchone()
            if not patient:
                conn.close()
                return jsonify({'success': False, 'message': 'Patient not found'}), 403
            
            appointment = conn.execute('SELECT * FROM appointments WHERE id = ? AND patient_id = ?', 
                                      (appointment_id, patient['id'])).fetchone()
            if not appointment:
                conn.close()
                return jsonify({'success': False, 'message': 'Unauthorized'}), 403
        else:
            appointment = conn.execute('SELECT * FROM appointments WHERE id = ?', (appointment_id,)).fetchone()
            if not appointment:
                conn.close()
                return jsonify({'success': False, 'message': 'Appointment not found'}), 404

        status = str(appointment['status'] or '').lower()
        if status in ('cancelled', 'completed'):
            conn.close()
            return jsonify({'success': False, 'message': f'Appointment already {appointment["status"]}'}), 400

        appt_date = str(appointment['appointment_date'] or '')
        appt_time = str(appointment['appointment_time'] or '')[:5]
        try:
            appt_dt = datetime.fromisoformat(f'{appt_date} {appt_time}')
        except Exception:
            appt_dt = None
        if appt_dt and appt_dt < datetime.now():
            conn.close()
            return jsonify({'success': False, 'message': 'Past appointments cannot be cancelled'}), 400
        
        conn.execute('UPDATE appointments SET status = "Cancelled", ai_insight = "Cancelled from dashboard" WHERE id = ?', (appointment_id,))
        conn.execute(
            '''
            INSERT INTO doctor_slots(doctor_id, slot_date, slot_time, slot_status, created_at, updated_at)
            VALUES(?,?,?,?,?,?)
            ON CONFLICT(doctor_id, slot_date, slot_time)
            DO UPDATE SET slot_status = excluded.slot_status, updated_at = excluded.updated_at
            ''',
            (appointment['doctor_id'], appt_date, appt_time, 'Available', datetime.now().isoformat(sep=' '), datetime.now().isoformat(sep=' ')),
        )
        appointment_ops.notify(conn,'Doctor','Appointment cancelled',appointment['appointment_id'],appointment['doctor_id'])
        if role!='Patient':
            appointment_ops.notify(conn,'Patient','Appointment cancelled',appointment['appointment_id'],appointment['patient_id'])
        conn.commit()
        conn.close()
        if role == 'Patient':
            patient, family_member = get_active_patient_context(session)
            if patient:
                create_notification(
                    patient['id'],
                    'appointment',
                    'Appointment cancelled',
                    f'Appointment #{appointment_id} has been cancelled.',
                    family_member_id=(family_member['id'] if family_member else None),
                )
        return jsonify({'success': True, 'message': 'Appointment cancelled'})
    except Exception as e:
        return access.fail('Unable to process request.', 500)

@app.route('/api/appointments/<int:appointment_id>/reschedule', methods=['PUT'])
@login_required
def reschedule_appointment_api(appointment_id):
    data = request.get_json(silent=True) or {}
    new_date = data.get('appointment_date')
    new_time = data.get('appointment_time')
    if not new_date or not new_time:
        return jsonify({'success': False, 'message': 'appointment_date and appointment_time are required'}), 400
    try:
        conn = get_db_connection()
        role = session.get('role')
        user_id = session.get('user_id')
        appointment = conn.execute('SELECT * FROM appointments WHERE id = ?', (appointment_id,)).fetchone()
        if not appointment:
            conn.close()
            return jsonify({'success': False, 'message': 'Appointment not found'}), 404

        if role == 'Patient':
            patient = conn.execute('SELECT id FROM patients WHERE user_id = ?', (user_id,)).fetchone()
            if not patient or appointment['patient_id'] != patient['id']:
                conn.close()
                return jsonify({'success': False, 'message': 'Unauthorized'}), 403
        elif role == 'Doctor':
            doctor = conn.execute('SELECT id FROM doctors WHERE user_id = ?', (user_id,)).fetchone()
            if not doctor or appointment['doctor_id'] != doctor['id']:
                conn.close()
                return jsonify({'success': False, 'message': 'Unauthorized'}), 403
        conn.close()
        result = reschedule_appointment(appointment_id, new_date, new_time)
        if result.get('success') and role == 'Patient':
            patient, family_member = get_active_patient_context(session)
            if patient:
                create_notification(
                    patient['id'],
                    'appointment',
                    'Appointment rescheduled',
                    f'Appointment #{appointment_id} moved to {new_date} at {new_time}.',
                    family_member_id=(family_member['id'] if family_member else None),
                )
        return jsonify(result)
    except Exception as e:
        return access.fail('Unable to process request.', 500)

@app.route('/api/departments', methods=['GET'])
@login_required
def get_departments_api():
    conn = get_db_connection()
    departments = conn.execute(
        '''
        SELECT id, department_code, name, floor, extension, description
        FROM departments
        ORDER BY name
        '''
    ).fetchall()
    conn.close()
    return jsonify([dict(d) for d in departments])

@app.route('/api/doctors/by-department', methods=['GET'])
@login_required
def doctors_by_department_api():
    department_id = request.args.get('department_id', type=int)
    conn = get_db_connection()
    if department_id:
        doctors = conn.execute(
            '''
            SELECT id, doctor_id, full_name, specialization, qualification, consultation_fee, schedule, shift_start, shift_end, availability_status
            FROM doctors
            WHERE department_id = ?
            ORDER BY full_name
            ''',
            (department_id,),
        ).fetchall()
    else:
        doctors = conn.execute(
            '''
            SELECT id, doctor_id, full_name, specialization, qualification, consultation_fee, schedule, shift_start, shift_end, availability_status
            FROM doctors
            ORDER BY full_name
            '''
        ).fetchall()
    conn.close()
    return jsonify([dict(d) for d in doctors])


@app.route('/api/patient/find-doctors', methods=['GET'])
@login_required
@role_required('Patient')
def patient_find_doctors_api():
    department = normalize_department_text(request.args.get('department', '').strip()) or None
    specialization = request.args.get('specialization', '').strip() or None
    symptoms = request.args.get('symptoms', '').strip() or None
    doctor_name = request.args.get('doctor_name', '').strip() or None
    date_text = request.args.get('date', '').strip()
    time_text = request.args.get('time', '').strip()
    part_of_day = request.args.get('part_of_day', '').strip() or None

    parsed = parse_datetime_preferences(f'{date_text} {time_text} {part_of_day}')
    date_iso = date_text or parsed.get('date') or (datetime.now().date() + timedelta(days=1)).isoformat()
    time_pref = parsed.get('time') if time_text or parsed.get('time') else None
    part_of_day_pref = part_of_day or parsed.get('part_of_day')
    filters = {
        'department': department,
        'specialization': specialization,
        'doctor_name': doctor_name,
        'symptoms': symptoms,
        'part_of_day': part_of_day_pref,
        'date_explicit': bool(date_text or parsed.get('date')),
    }
    exact, nearest, resolved_date = get_available_doctors_for_datetime(date_iso, time_pref, filters=filters)
    return jsonify({'success': True, 'date': resolved_date, 'time': time_pref, 'exact_matches': exact, 'nearest_matches': nearest})

@app.route('/api/patient/profile', methods=['GET'])
@login_required
@role_required('Patient')
def patient_profile_api():
    conn = get_db_connection()
    patient = conn.execute(
        '''
        SELECT
            p.id, p.patient_id, p.full_name, p.age, p.gender, p.blood_group, p.phone, p.email,
            p.address, p.city, p.symptoms, p.diagnosis_summary, p.disease_condition, p.chronic_conditions, p.allergies,
            p.status, p.registration_date,
            d.full_name AS assigned_doctor, dep.name AS department_name
        FROM patients p
        LEFT JOIN doctors d ON d.id = p.assigned_doctor_id
        LEFT JOIN departments dep ON dep.id = p.assigned_department_id
        WHERE p.user_id = ?
        ''',
        (session.get('user_id'),),
    ).fetchone()
    conn.close()
    if not patient:
        return jsonify({'success': False, 'message': 'Patient profile not found'}), 404
    return jsonify({'success': True, 'profile': dict(patient)})

@app.route('/api/patient/lab-status', methods=['GET'])
@login_required
@role_required('Patient')
def patient_lab_status_api():
    rows = get_patient_lab_status(session.get('user_id'))
    return jsonify({'success': True, 'tests': rows})


@app.route('/api/patient/reports', methods=['GET'])
@login_required
@role_required('Patient')
def patient_reports_api():
    patient, _ = get_active_patient_context(session)
    if not patient:
        return jsonify({'success': True, 'reports': []})
    report_type = request.args.get('type', '').strip() or None
    reports = get_patient_reports(patient['id'], report_type=report_type)
    payload = []
    for report in reports:
        item = _normalize_report_payload(report)
        item['view_url'] = f"/report/view/{report['id']}"
        item['title'] = report.get('report_title') or report.get('title')
        item['summary'] = report.get('summary') or report.get('diagnosis')
        payload.append(item)
    return jsonify({'success': True, 'reports': payload})


@app.route('/api/patient/chat-history', methods=['GET'])
@login_required
@role_required('Patient')
def patient_chat_history_api():
    patient = _get_current_patient()
    if not patient:
        return jsonify({'success': True, 'history': []})
    limit = request.args.get('limit', default=80, type=int)
    rows = get_chat_history(patient['id'], limit=limit)
    return jsonify({'success': True, 'history': rows})


@app.route('/api/patient/symptom-analyze', methods=['POST'])
@login_required
@role_required('Patient')
def patient_symptom_analyze_api():
    data = request.get_json()
    symptoms = (data.get('symptoms') or '').strip()
    if not symptoms:
        return jsonify({'success': False, 'message': 'Please enter symptoms for analysis.'}), 400
    patient, family_member = get_active_patient_context(session)
    if not patient:
        return jsonify({'success': False, 'message': 'Patient profile not found'}), 404
    result = analyze_symptoms(
        patient['id'],
        symptoms,
        analysis_source='dashboard',
        family_member_id=(family_member['id'] if family_member else None),
    )
    create_notification(
        patient['id'],
        'reminder' if not result['emergency'] else 'emergency',
        'Symptom triage completed',
        f"Severity: {result['severity'].upper()} | Suggested department: {result['suggested_department']}",
        family_member_id=(family_member['id'] if family_member else None),
    )
    return jsonify({'success': True, **result})


@app.route('/api/patient/notifications', methods=['GET'])
@login_required
@role_required('Patient')
def patient_notifications_api():
    patient, family_member = get_active_patient_context(session)
    if not patient:
        return jsonify({'success': True, 'notifications': [], 'unread_count': 0})
    unread_only = request.args.get('unread') == '1'
    rows, unread_count = get_notifications(
        patient['id'],
        family_member_id=(family_member['id'] if family_member else None),
        unread_only=unread_only,
    )
    return jsonify({'success': True, 'notifications': rows, 'unread_count': unread_count})


@app.route('/api/patient/notifications/<int:notification_id>/read', methods=['POST'])
@login_required
@role_required('Patient')
def patient_mark_notification_read_api(notification_id):
    patient, _ = get_active_patient_context(session)
    if not patient:
        return jsonify({'success': False, 'message': 'Patient profile not found'}), 404
    mark_notification_read(patient['id'], notification_id)
    return jsonify({'success': True})


@app.route('/api/patient/notifications/read-all', methods=['POST'])
@login_required
@role_required('Patient')
def patient_mark_all_notifications_read_api():
    patient, _ = get_active_patient_context(session)
    if not patient:
        return jsonify({'success': False, 'message': 'Patient profile not found'}), 404
    mark_all_notifications_read(patient['id'])
    return jsonify({'success': True})

@app.route('/api/notifications', methods=['GET'])
@login_required
def role_notifications_api():
    role = session.get('role')
    user_id = session.get('user_id')
    unread_only = request.args.get('unread') == '1'
    rows, unread = get_role_notifications(role, user_id, unread_only=unread_only)
    return jsonify({'success': True, 'notifications': rows, 'unread_count': unread})


@app.route('/api/notifications/<int:notification_id>/read', methods=['POST'])
@login_required
def role_mark_notification_read_api(notification_id):
    role = session.get('role')
    user_id = session.get('user_id')
    mark_role_notification_read(role, user_id, notification_id)
    return jsonify({'success': True})


@app.route('/api/notifications/read-all', methods=['POST'])
@login_required
def role_mark_all_notifications_read_api():
    role = session.get('role')
    user_id = session.get('user_id')
    mark_all_role_notifications_read(role, user_id)
    return jsonify({'success': True})


@app.route('/api/patient/dashboard-summary', methods=['GET'])
@login_required
@role_required('Patient')
def patient_dashboard_summary_api():
    patient, family_member = get_active_patient_context(session)
    if not patient:
        return jsonify({'success': False, 'message': 'Patient profile not found'}), 404
    summary = get_patient_summary(
        patient['id'],
        family_member_id=(family_member['id'] if family_member else None),
    )
    return jsonify({'success': True, **summary})


@app.route('/api/patient/medical-records', methods=['GET'])
@login_required
@role_required('Patient')
def patient_medical_records_api():
    patient, family_member = get_active_patient_context(session)
    if not patient:
        return jsonify({'success': True, 'records': []})
    conn = get_db_connection()
    doctor_filter = request.args.get('doctor', '').strip().lower()
    department_filter = request.args.get('department', '').strip().lower()
    date_from = request.args.get('date_from')
    date_to = request.args.get('date_to')
    params = [patient['id']]
    where = 'mr.patient_id = ?'
    if family_member:
        where += ' AND (mr.family_member_id = ? OR mr.family_member_id IS NULL)'
        params.append(family_member['id'])
    else:
        where += ' AND mr.family_member_id IS NULL'
    if doctor_filter:
        where += ' AND lower(d.full_name) LIKE ?'
        params.append(f'%{doctor_filter}%')
    if department_filter:
        where += ' AND lower(dep.name) LIKE ?'
        params.append(f'%{department_filter}%')
    if date_from:
        where += ' AND mr.record_date >= ?'
        params.append(date_from)
    if date_to:
        where += ' AND mr.record_date <= ?'
        params.append(date_to)

    rows = conn.execute(
        f'''
        SELECT mr.id, mr.record_date, mr.diagnosis, mr.doctor_notes, mr.allergies, mr.treatment_history,
               mr.report_reference, d.full_name AS doctor_name, dep.name AS department_name
        FROM medical_records mr
        LEFT JOIN doctors d ON d.id = mr.doctor_id
        LEFT JOIN departments dep ON dep.id = mr.department_id
        WHERE {where}
        ORDER BY mr.record_date DESC
        ''',
        params,
    ).fetchall()
    conn.close()
    return jsonify({'success': True, 'records': [dict(r) for r in rows]})


@app.route('/api/patient/prescriptions', methods=['GET'])
@login_required
@role_required('Patient')
def patient_prescriptions_api():
    patient, family_member = get_active_patient_context(session)
    if not patient:
        return jsonify({'success': True, 'prescriptions': []})
    status_filter = request.args.get('status', '').strip().lower()
    doctor_id = request.args.get('doctor_id', type=int)
    conn = get_db_connection()
    params = [patient['id']]
    where = 'patient_id = ?'
    if family_member:
        where += ' AND (family_member_id = ? OR family_member_id IS NULL)'
        params.append(family_member['id'])
    else:
        where += ' AND family_member_id IS NULL'
    if status_filter in ('active', 'completed'):
        where += ' AND status = ?'
        params.append(status_filter)
    if doctor_id:
        doctor_row = conn.execute('SELECT id, full_name, department, specialization FROM doctors WHERE id = ?', (doctor_id,)).fetchone()
        if not doctor_row:
            conn.close()
            return jsonify({'success': False, 'message': 'Selected doctor was not found.'}), 404
        where += ' AND doctor_id = ?'
        params.append(doctor_id)
    rows = conn.execute(
        f'''
        SELECT id, doctor_id, appointment_id, medicine_name, dosage, schedule, frequency, timing,
               duration_days, instructions, remarks, refill_required, status, prescription_status,
               start_date, end_date, prescribed_date, created_at
        FROM prescriptions
        WHERE {where}
        ORDER BY COALESCE(prescribed_date, start_date, created_at) DESC, created_at DESC
        ''',
        params,
    ).fetchall()
    conn.close()
    payload = {'success': True, 'prescriptions': [dict(r) for r in rows]}
    if doctor_id and not rows:
        payload['message'] = 'No prescription found for this doctor.'
    return jsonify(payload)


@app.get('/api/patient/prescriptions/<int:rx_id>/download')
@login_required
@role_required('Patient')
def prescription_text(rx_id):
    # Reuse the existing patient/family scope before preparing a native download.
    rows=patient_prescriptions_api().get_json().get('prescriptions', [])
    row=next((r for r in rows if r['id']==rx_id),None)
    if not row:
        return access.fail('Prescription not found.',404)
    from services.pdf_service import _format_date_display
    lines=['Prescription','-----------',
           'Medicine: '+str(row['medicine_name'] or '-'),
           'Dosage: '+str(row['dosage'] or '-'),
           'Frequency: '+str(row['frequency'] or row['schedule'] or '-'),
           'Duration: '+str(row['duration_days'] or '-')+' day(s)',
           'Timing: '+str(row['timing'] or '-'),
           'Instructions: '+str(row['instructions'] or '-'),
           'Prescribed Date: '+_format_date_display(row['prescribed_date'] or row['start_date'])]
    return app.response_class('\n'.join(lines),mimetype='text/plain',
                               headers={'Content-Disposition':f'attachment; filename=prescription-{rx_id}.txt'})


@app.route('/api/patient/alerts', methods=['GET'])
@login_required
@role_required('Patient')
def patient_alerts_api():
    patient, family_member = get_active_patient_context(session)
    if not patient:
        return jsonify({'success': True, 'alerts': []})
    alerts = get_predictive_alerts(
        patient['id'],
        family_member_id=(family_member['id'] if family_member else None),
    )
    return jsonify({'success': True, 'alerts': alerts})


def _ensure_report_access(report):
    role = session.get('role')
    user_id = session.get('user_id')
    if role == 'Administrator' or (role == 'Lab' and report['lab_test_request_id']):
        return True
    if role == 'Patient':
        patient = _get_current_patient()
        return bool(patient and report['patient_id'] == patient['id'])
    if role == 'Doctor':
        conn = get_db_connection()
        doctor = conn.execute('SELECT id FROM doctors WHERE user_id = ?', (user_id,)).fetchone()
        conn.close()
        return bool(doctor and report['doctor_id'] == doctor['id'])
    return False

def report_path_to_url(path):
    if not path:
        return None
    filename = os.path.basename(str(path).replace("\\", "/"))
    if not filename:
        return None
    return url_for("static", filename=f"reports/{filename}")


def _normalize_report_payload(report):
    item = dict(report or {})
    original_path = item.get('download_path') or item.get('file_path') or item.get('report_file_path')
    converted_url = report_path_to_url(original_path) if original_path else None
    filename = os.path.basename(str(original_path or '').replace("\\", "/"))
    static_candidate = os.path.join(app.static_folder or 'static', 'reports', filename) if filename else ''
    file_exists = bool(
        original_path and (
            os.path.exists(str(original_path))
            or (static_candidate and os.path.exists(static_candidate))
        )
    )
    status_text = str(item.get('status') or '').lower()
    ready_states = {'ready', 'report ready', 'completed', 'delivered', 'available'}
    is_ready = status_text in ready_states
    if converted_url and not file_exists:
        converted_url = None
        item['download_message'] = 'Report file not found. Please contact lab staff.'
    elif converted_url:
        item['download_message'] = ''
    elif is_ready:
        item['download_message'] = 'Report file not found. Please contact lab staff.'
    else:
        item['download_message'] = 'Report is not ready yet. Please check later.'
    logger.info('report path normalize original_download_path=%s converted_download_url=%s', original_path, converted_url)
    item.pop('download_path', None)
    item.pop('file_path', None)
    item.pop('report_file_path', None)
    item['download_url'] = f"/reports/{item['id']}/download" if item.get('id') and is_ready else None
    return item


def _resolve_report_pdf_path(report):
    if report_file_exists(report):
        return report['file_path']
    generated = generate_report_pdf(report['id'])
    return generated


@app.route('/report/view/<int:report_id>', methods=['GET'])
@app.route('/reports/<int:report_id>/view', methods=['GET'])
@login_required
def view_report_pdf(report_id):
    report = get_report_by_id(report_id)
    if not report:
        return 'Report not found', 404
    if not _ensure_report_access(report):
        return 'Access denied', 403
    try:
        path = _resolve_report_pdf_path(report)
    except Exception as exc:
        return str(exc), 500
    if not os.path.exists(path):
        return 'Report file missing', 404
    return send_file(path, mimetype='application/pdf', as_attachment=False, download_name=os.path.basename(path))


@app.route('/report/download/<int:report_id>', methods=['GET'])
@app.route('/reports/<int:report_id>/download', methods=['GET'])
@login_required
def download_report_pdf(report_id):
    report = get_report_by_id(report_id)
    if not report:
        return 'Report not found', 404
    if not _ensure_report_access(report):
        return 'Access denied', 403
    try:
        path = _resolve_report_pdf_path(report)
    except Exception as exc:
        return str(exc), 500
    if not os.path.exists(path):
        return 'Report file missing', 404
    return send_file(path, mimetype='application/pdf', as_attachment=True, download_name=os.path.basename(path))


@app.route('/api/patient/bed-availability', methods=['GET'])
@login_required
@role_required('Patient')
def patient_bed_availability_api():
    conn = get_db_connection()
    rows = conn.execute(
        '''
        SELECT ward_name, COUNT(*) AS total, SUM(CASE WHEN status = 'Available' THEN 1 ELSE 0 END) AS available
        FROM beds
        GROUP BY ward_name
        ORDER BY ward_name
        '''
    ).fetchall()
    conn.close()
    return jsonify({'success': True, 'beds': [dict(r) for r in rows]})


@app.route('/api/patient/emergency', methods=['POST'])
@login_required
@role_required('Patient')
def patient_emergency_api():
    data = request.get_json() or {}
    trigger_text = (data.get('message') or 'Emergency help requested').strip()
    patient, family_member = get_active_patient_context(session)
    if not patient:
        return jsonify({'success': False, 'message': 'Patient profile not found'}), 404
    from agents.patient_features import trigger_emergency_event
    guidance = trigger_emergency_event(
        patient['id'],
        trigger_text,
        family_member_id=(family_member['id'] if family_member else None),
    )
    return jsonify({'success': True, 'guidance': guidance})


@app.route('/api/patient/family', methods=['GET', 'POST', 'PUT'])
@login_required
@role_required('Patient')
def patient_family_api():
    user_id = session.get('user_id')
    if request.method == 'GET':
        return jsonify({'success': True, 'members': get_family_members(user_id)})

    data = request.get_json() or {}
    relation = (data.get('relation') or '').strip()
    full_name = (data.get('full_name') or '').strip()
    age = data.get('age')
    gender = data.get('gender')
    blood_group = data.get('blood_group')
    phone = data.get('phone')
    if not relation or not full_name:
        return jsonify({'success': False, 'message': 'relation and full_name are required'}), 400

    if request.method == 'POST':
        add_family_member(user_id, relation, full_name, age, gender, blood_group, phone)
    else:
        family_member_id = data.get('id')
        if not family_member_id:
            return jsonify({'success': False, 'message': 'id is required for update'}), 400
        update_family_member(user_id, family_member_id, relation, full_name, age, gender, blood_group, phone)
    return jsonify({'success': True, 'members': get_family_members(user_id)})


@app.route('/api/patient/family/select', methods=['POST'])
@login_required
@role_required('Patient')
def patient_family_select_api():
    data = request.get_json() or {}
    member_id = data.get('family_member_id')
    if member_id is None:
        session.pop('selected_family_member_id', None)
        return jsonify({'success': True, 'selected_family_member_id': None})
    conn = get_db_connection()
    row = conn.execute(
        'SELECT id FROM family_members WHERE id = ? AND patient_user_id = ?',
        (member_id, session.get('user_id')),
    ).fetchone()
    conn.close()
    if not row:
        return jsonify({'success': False, 'message': 'Family member not found'}), 404
    session['selected_family_member_id'] = row['id']
    return jsonify({'success': True, 'selected_family_member_id': row['id']})

@app.route('/api/inventory', methods=['GET'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def get_inventory():
    filters = {
        'q': request.args.get('q', '').strip(),
        'status': request.args.get('status', '').strip(),
        'category': request.args.get('category', '').strip(),
        'location_id': request.args.get('location_id', type=int),
    }
    inventory = get_all_inventory(filters=filters)
    return jsonify([dict(i) for i in inventory])


@app.route('/api/inventory/alerts', methods=['GET'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def inventory_alerts_api():
    limit = request.args.get('limit', type=int)
    alerts = fetch_inventory_alerts(limit=limit if isinstance(limit, int) and limit > 0 else None)
    return jsonify({'data': alerts})

@app.route('/api/inventory/stats', methods=['GET'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def inventory_stats():
    stats = get_inventory_overview()
    return jsonify(stats)

@app.route('/api/inventory/add', methods=['POST'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def add_inventory():
    data = request.get_json()
    result = add_inventory_item(
        data['item_name'],
        data['category'],
        data['stock_level'],
        data['unit'],
        data['supplier'],
        data.get('expiry_date'),
        data.get('min_stock_level', 25),
        data.get('max_stock_level', 500),
        data.get('location_name', 'Central Store'),
        actor_user_id=session.get('user_id'),
    )
    return jsonify(result)

@app.route('/api/inventory/update', methods=['POST'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def update_inventory():
    data = request.get_json()
    result = update_stock_level(data['item_id'], data['new_stock_level'], actor_user_id=session.get('user_id'), actor_role=session.get('role'), note='Updated from inventory dashboard')
    return jsonify(result)

@app.route('/api/inventory/predict', methods=['POST'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def predict_inventory():
    try:
        updates = predict_stock_needs()
    except RuntimeError:
        return access.fail('Inventory prediction unavailable. Check Gemini configuration.',503)
    return jsonify({'success': True, 'updates': updates})

@app.route('/api/inventory/approve', methods=['POST'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def approve_inventory():
    data = request.get_json()
    result = approve_restock(data['item_id'])
    return jsonify(result)

@app.route('/api/inventory/create', methods=['POST'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def create_inventory_item():
    data = request.get_json()
    try:
        result = add_inventory_item(
            data['item_name'],
            data['category'],
            int(data['stock_level']),
            data['unit'],
            data['supplier'],
            data.get('expiry_date'),
            int(data.get('min_stock_level', 25)),
            int(data.get('max_stock_level', 500)),
            data.get('location_name', 'Central Store'),
            actor_user_id=session.get('user_id'),
        )
        return jsonify(result)
    except Exception as e:
        return access.fail('Unable to process request.', 500)

@app.route('/api/inventory/<int:item_id>', methods=['DELETE'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def delete_inventory_item(item_id):
    try:
        conn = get_db_connection()
        conn.execute('DELETE FROM inventory_audit_logs WHERE inventory_item_id = ?', (item_id,))
        conn.execute('DELETE FROM inventory_usage_events WHERE inventory_item_id = ?', (item_id,))
        conn.execute('DELETE FROM reorder_requests WHERE inventory_item_id = ?', (item_id,))
        conn.execute('DELETE FROM inventory_transfer_logs WHERE inventory_item_id = ?', (item_id,))
        conn.execute('DELETE FROM inventory_location_stock WHERE inventory_item_id = ?', (item_id,))
        conn.execute('DELETE FROM low_stock_alerts WHERE inventory_item_id = ?', (item_id,))
        conn.execute('DELETE FROM stock_issue_records WHERE inventory_item_id = ?', (item_id,))
        conn.execute('DELETE FROM purchase_records WHERE inventory_item_id = ?', (item_id,))
        conn.execute('DELETE FROM stock_batches WHERE inventory_item_id = ?', (item_id,))
        conn.execute('DELETE FROM inventory_items WHERE id = ?', (item_id,))
        conn.commit()
        conn.close()
        return jsonify({'success': True, 'message': 'Item deleted'})
    except Exception as e:
        return access.fail('Unable to process request.', 500)

@app.route('/api/inventory/<int:item_id>/update', methods=['PUT'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def update_inventory_stock(item_id):
    data = request.get_json()
    try:
        result = update_stock_level(item_id, int(data['stock_level']), actor_user_id=session.get('user_id'), actor_role=session.get('role'), note='Stock corrected from inventory table')
        return jsonify(result)
    except Exception as e:
        return access.fail('Unable to process request.', 500)

@app.route('/api/patient-flow/beds', methods=['GET'])
@login_required
@role_required('Administrator', 'Receptionist', 'Doctor')
def get_beds():
    beds = get_all_beds()
    return jsonify([dict(b) for b in beds])

@app.route('/api/patient-flow/stats', methods=['GET'])
@login_required
@role_required('Administrator', 'Receptionist', 'Doctor')
def patient_flow_stats():
    stats = get_patient_flow_stats()
    return jsonify(stats)

@app.route('/api/patient-flow/ward-summary', methods=['GET'])
@login_required
@role_required('Administrator', 'Receptionist', 'Doctor')
def ward_summary():
    summary = get_ward_summary()
    return jsonify(summary)


@app.route('/api/patient-flow/entries', methods=['GET'])
@login_required
@role_required('Administrator', 'Receptionist', 'Doctor')
def patient_flow_entries_api():
    rows = get_flow_entries(
        search=request.args.get('search', '').strip() or None,
        department=request.args.get('department', '').strip() or None,
        status=request.args.get('status', '').strip() or None,
    )
    from agents.patient_flow_agent import ALLOWED_STAGE_MOVES
    rows=[dict(row) for row in rows]
    for row in rows:
        moves=ALLOWED_STAGE_MOVES.get(row['current_status'],set())
        if session['role']=='Receptionist':
            moves=moves & {'Waiting','Called for consultation'}
        row['moves']=sorted(moves)
    return jsonify({'success': True, 'entries': rows})


@app.route('/api/patient-flow/queue', methods=['GET'])
@login_required
@role_required('Administrator', 'Receptionist', 'Doctor')
def patient_flow_queue_api():
    dep = request.args.get('department', '').strip() or None
    rows = get_department_queue(dep)
    return jsonify({'success': True, 'queue': rows})


@app.route('/api/patient-flow/alerts', methods=['GET'])
@login_required
@role_required('Administrator', 'Receptionist', 'Doctor')
def patient_flow_alerts_api():
    unread_only = request.args.get('unread_only', 'false').lower() == 'true'
    rows = get_flow_alerts(unread_only=unread_only, limit=request.args.get('limit', default=80, type=int))
    return jsonify({'success': True, 'alerts': rows})


@app.route('/api/patient-flow/timeline/<token>', methods=['GET'])
@login_required
@role_required('Administrator', 'Receptionist', 'Doctor')
def patient_flow_timeline_api(token):
    rows = get_flow_timeline(token)
    return jsonify({'success': True, 'timeline': rows})


@app.route('/api/patient-flow/dashboard', methods=['GET'])
@login_required
@role_required('Administrator', 'Receptionist', 'Doctor')
def patient_flow_dashboard_api():
    dep = request.args.get('department', '').strip() or None
    data = get_patient_flow_dashboard(dep)
    return jsonify({'success': True, **data})


@app.route('/api/patient-flow/analytics', methods=['GET'])
@login_required
@role_required('Administrator', 'Receptionist', 'Doctor')
def patient_flow_analytics_api():
    data = get_patient_flow_analytics()
    return jsonify({'success': True, **data})


@app.route('/api/patient-flow/register', methods=['POST'])
@login_required
@role_required('Administrator', 'Receptionist', 'Doctor')
def patient_flow_register_api():
    data = request.get_json()
    if data.get('patient_id'):
        conn=get_db_connection()
        patient=conn.execute('SELECT full_name,age,gender,assigned_doctor_id,department FROM patients WHERE id=?',(data['patient_id'],)).fetchone()
        conn.close()
        if not patient:
            return access.fail('Unknown patient.',400)
        if session['role']=='Doctor':
            doctor=_get_current_doctor()
            if not doctor or doctor['id']!=patient['assigned_doctor_id']:
                return access.fail()
        data.update(patient_name=patient['full_name'],age=patient['age'],gender=patient['gender'],
                    doctor_id=patient['assigned_doctor_id'],department=patient['department'])
    result = register_patient_entry(
        patient_name=(data.get('patient_name') or '').strip(),
        age=data.get('age'),
        gender=(data.get('gender') or '').strip() or None,
        symptoms=(data.get('symptoms') or '').strip(),
        department=(data.get('department') or '').strip() or None,
        priority=(data.get('priority') or 'Normal').strip(),
        entry_type=(data.get('entry_type') or 'walk-in').strip(),
        patient_id=data.get('patient_id'),
        doctor_id=data.get('doctor_id'),
        appointment_id=data.get('appointment_id'),
        actor_user_id=session.get('user_id'),
        actor_role=session.get('role'),
    )
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/patient-flow/transition', methods=['POST'])
@login_required
@role_required('Administrator', 'Receptionist', 'Doctor')
def patient_flow_transition_api():
    data = request.get_json()
    token = (data.get('token') or '').strip()
    stage = (data.get('stage') or '').strip()
    if not token or not stage:
        return jsonify({'success': False, 'message': 'token and stage are required'}), 400
    result = transition_patient_stage(
        token=token,
        new_stage=stage,
        actor_user_id=session.get('user_id'),
        actor_role=session.get('role'),
        action_source='dashboard',
        notes=(data.get('notes') or '').strip(),
    )
    if result.get('success') and stage == 'Sent to lab':
        entry = find_patient_flow(token)
        test_type = (data.get('test_type') or 'General Lab Panel').strip()
        if entry and entry.get('patient_id'):
            doctor_id = entry.get('doctor_id')
            if not doctor_id and session.get('role') == 'Doctor':
                doc = _get_current_doctor()
                doctor_id = doc['id'] if doc else None
            if doctor_id:
                create_lab_request(
                    patient_id=entry['patient_id'],
                    test_type=test_type,
                    doctor_id=doctor_id,
                    requested_by_role=session.get('role'),
                    requested_by_user_id=session.get('user_id'),
                    priority='Urgent' if entry.get('priority_level') == 'Urgent' else 'Normal',
                )
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/patient-flow/call-next', methods=['POST'])
@login_required
@role_required('Administrator', 'Receptionist', 'Doctor')
def patient_flow_call_next_api():
    data = request.get_json()
    dep = (data.get('department') or '').strip()
    if not dep:
        return jsonify({'success': False, 'message': 'department is required'}), 400
    result = call_next_patient(dep, actor_user_id=session.get('user_id'), actor_role=session.get('role'))
    return jsonify(result), (200 if result.get('success') else 400)

@app.route('/api/patient-flow/allocate', methods=['POST'])
@login_required
@role_required('Administrator', 'Receptionist', 'Doctor')
def allocate_bed_api():
    data = request.get_json()
    # Doctor approves the allocation here
    result = allocate_bed(
        data['bed_id'],
        data.get('patient_id'),
        data.get('estimated_discharge'),
        ai_triggered=True
    )
    return jsonify(result)

@app.route('/api/patient-flow/<int:bed_id>/discharge', methods=['POST'])
@login_required
@role_required('Administrator', 'Receptionist', 'Doctor') # Doctors can discharge too
def discharge_patient_api(bed_id):
    return jsonify(discharge_patient(bed_id))

@app.route('/api/admin/add-bed', methods=['POST'])
@login_required
@role_required('Administrator')
def add_bed_api():
    data = request.get_json()
    try:
        conn = get_db_connection()
        conn.execute('INSERT INTO beds (ward_name, bed_number, status) VALUES (?, ?, ?)',
                    (data['ward_name'], data['bed_number'], 'Available'))
        conn.commit()
        conn.close()
        log_admin_action(session.get('user_id'), 'BED_CREATED', 'beds', data['bed_number'], data['ward_name'])
        return jsonify({'success': True, 'message': 'Bed added successfully'})
    except Exception as e:
        return access.fail('Unable to process request.', 500)

@app.route('/api/admin/online-doctors', methods=['GET'])
@login_required
@role_required('Administrator')
def get_online_doctors():
    try:
        conn = get_db_connection()
        
        # Get users active in last 5 minutes (adjust timezone as needed, assuming local)
        cutoff = datetime.now() - timedelta(minutes=5)
        
        online_users = conn.execute('SELECT id, full_name, role FROM users WHERE role = "Doctor" AND last_active > ?', 
                                  (cutoff,)).fetchall()
        
        online_data = []
        for u in online_users:
            # Get doctor details for department
            doc = conn.execute('SELECT department FROM doctors WHERE user_id = ?', (u['id'],)).fetchone()
            dept = doc['department'] if doc else 'General'
            online_data.append({
                'name': u['full_name'],
                'department': dept,
                'status': 'Online'
            })
            
        conn.close()
        return jsonify(online_data)
    except Exception as e:
        print(f"Error fetching online doctors: {e}")
        return jsonify([])

@app.route('/api/doctor/patients', methods=['GET'])
@login_required
@role_required('Doctor')
def doctor_patients_api():
    conn = get_db_connection()
    doctor = conn.execute('SELECT id FROM doctors WHERE user_id = ?', (session.get('user_id'),)).fetchone()
    if not doctor:
        conn.close()
        return jsonify([])
    patients = conn.execute(
        '''
        SELECT id, patient_id, full_name, age, gender, blood_group, status, symptoms, diagnosis_summary, disease_condition, allergies, chronic_conditions
        FROM patients
        WHERE assigned_doctor_id = ?
        ORDER BY full_name
        ''',
        (doctor['id'],),
    ).fetchall()
    conn.close()
    return jsonify([dict(p) for p in patients])

@app.route('/api/doctor/patients/search', methods=['GET'])
@login_required
@role_required('Doctor')
def doctor_patient_search_api():
    query = request.args.get('q', '').strip().lower()
    conn = get_db_connection()
    doctor = conn.execute('SELECT id FROM doctors WHERE user_id = ?', (session.get('user_id'),)).fetchone()
    if not doctor:
        conn.close()
        return jsonify([])
    rows = conn.execute(
        '''
        SELECT DISTINCT p.id, p.patient_id, p.full_name, p.age, p.gender, p.blood_group, p.status, p.symptoms, p.diagnosis_summary, p.disease_condition, p.allergies, p.chronic_conditions
        FROM patients p
        LEFT JOIN appointments a ON a.patient_id = p.id AND a.doctor_id = ?
        WHERE p.assigned_doctor_id = ? AND (
            lower(p.full_name) LIKE ? OR lower(p.patient_id) LIKE ? OR lower(p.phone) LIKE ? OR lower(COALESCE(a.appointment_id,'')) LIKE ?
        )
        ORDER BY p.full_name
        LIMIT 20
        ''',
        (doctor['id'], doctor['id'], f'%{query}%', f'%{query}%', f'%{query}%', f'%{query}%'),
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route('/api/doctor/patients/<int:patient_id>/details', methods=['GET'])
@login_required
@role_required('Doctor')
def doctor_patient_details_api(patient_id):
    conn = get_db_connection()
    doctor = conn.execute('SELECT id FROM doctors WHERE user_id = ?', (session.get('user_id'),)).fetchone()
    if not doctor:
        conn.close()
        return jsonify({'success': False, 'message': 'Doctor profile missing'}), 404
    patient = conn.execute(
        '''
        SELECT id, patient_id, full_name, age, gender, blood_group, phone, email, address, status, symptoms, diagnosis_summary,
               disease_condition, allergies, chronic_conditions
        FROM patients
        WHERE id = ? AND assigned_doctor_id = ?
        ''',
        (patient_id, doctor['id']),
    ).fetchone()
    if not patient:
        conn.close()
        return jsonify({'success': False, 'message': 'Patient not found'}), 404
    appointments = conn.execute(
        '''
        SELECT id, appointment_date, appointment_time, status, reason_for_visit, notes
        FROM appointments
        WHERE patient_id = ? AND doctor_id = ?
        ORDER BY appointment_date DESC, appointment_time DESC
        LIMIT 20
        ''',
        (patient_id, doctor['id']),
    ).fetchall()
    records = conn.execute(
        '''
        SELECT record_date, diagnosis, doctor_notes, treatment_history
        FROM medical_records
        WHERE patient_id = ? AND doctor_id = ?
        ORDER BY record_date DESC
        LIMIT 20
        ''',
        (patient_id, doctor['id']),
    ).fetchall()
    prescriptions = conn.execute(
        '''
        SELECT medicine_name, dosage, schedule, duration_days, instructions, status, start_date, end_date
        FROM prescriptions
        WHERE patient_id = ? AND doctor_id = ?
        ORDER BY created_at DESC
        LIMIT 20
        ''',
        (patient_id, doctor['id']),
    ).fetchall()
    reports = conn.execute(
        '''
        SELECT id, COALESCE(report_title, title) AS title, COALESCE(department, report_type) AS report_type,
               diagnosis, COALESCE(summary, doctor_notes) AS summary, report_date, status
        FROM reports
        WHERE patient_id = ? AND doctor_id = ?
        ORDER BY report_date DESC, id DESC
        LIMIT 20
        ''',
        (patient_id, doctor['id']),
    ).fetchall()
    conn.close()
    report_rows = [dict(r) for r in reports]
    for report in report_rows:
        report['view_url'] = f"/report/view/{report['id']}"
        report['download_url'] = f"/report/download/{report['id']}"
    return jsonify(
        {
            'success': True,
            'patient': dict(patient),
            'appointments': [dict(r) for r in appointments],
            'records': [dict(r) for r in records],
            'prescriptions': [dict(r) for r in prescriptions],
            'reports': report_rows,
            'follow_up_recommendation': 'Continue prescribed treatment and schedule review in 7-14 days.',
        }
    )

@app.route('/api/doctor/lab-requests', methods=['GET'])
@login_required
@role_required('Doctor')
def doctor_lab_requests_api():
    rows = list_lab_requests(role='Doctor', user_id=session.get('user_id'), filter_key=request.args.get('filter', 'all'))
    return jsonify({'success': True, 'requests': rows})


@app.route('/api/doctor/profile', methods=['GET'])
@login_required
@role_required('Doctor')
def doctor_profile_api():
    doctor = _get_current_doctor()
    if not doctor:
        return jsonify({'success': False, 'message': 'Doctor profile missing'}), 404
    return jsonify({'success': True, 'doctor': dict(doctor)})


@app.route('/api/doctor/analytics', methods=['GET'])
@login_required
@role_required('Doctor')
def doctor_analytics_api():
    doctor = _get_current_doctor()
    if not doctor:
        return jsonify({'success': False, 'message': 'Doctor profile missing'}), 404
    conn = get_db_connection()
    today = datetime.now().date().isoformat()
    week_end = (datetime.now().date() + timedelta(days=7)).isoformat()
    total_patients = conn.execute('SELECT COUNT(*) FROM patients WHERE assigned_doctor_id = ?', (doctor['id'],)).fetchone()[0]
    appointments_today = conn.execute('SELECT COUNT(*) FROM appointments WHERE doctor_id = ? AND appointment_date = ?', (doctor['id'], today)).fetchone()[0]
    completed_consultations = conn.execute('SELECT COUNT(*) FROM consultations WHERE doctor_id = ? AND consultation_status = ?', (doctor['id'], 'completed')).fetchone()[0]
    pending_appointments = conn.execute("SELECT COUNT(*) FROM appointments WHERE doctor_id = ? AND status IN ('Booked','Rescheduled')", (doctor['id'],)).fetchone()[0]
    prescriptions_issued = conn.execute('SELECT COUNT(*) FROM prescriptions WHERE doctor_id = ?', (doctor['id'],)).fetchone()[0]
    pending_lab_reviews = conn.execute(
        '''
        SELECT COUNT(*)
        FROM lab_reports lr
        JOIN lab_tests lt ON lt.id = lr.lab_test_id
        WHERE lt.doctor_id = ? AND COALESCE(lr.reviewed_by_doctor, 0) = 0
        ''',
        (doctor['id'],),
    ).fetchone()[0]
    emergency_cases = conn.execute("SELECT COUNT(*) FROM emergency_cases WHERE doctor_id = ? AND status != 'Resolved'", (doctor['id'],)).fetchone()[0]
    follow_up_week = conn.execute(
        '''
        SELECT COUNT(*)
        FROM consultations
        WHERE doctor_id = ? AND follow_up_date >= ? AND follow_up_date <= ?
        ''',
        (doctor['id'], today, week_end),
    ).fetchone()[0]
    recent_consults = conn.execute(
        '''
        SELECT c.consultation_id, c.visit_date, p.full_name AS patient_name, c.diagnosis, c.consultation_status
        FROM consultations c
        JOIN patients p ON p.id = c.patient_id
        WHERE c.doctor_id = ?
        ORDER BY c.visit_date DESC, c.id DESC
        LIMIT 8
        ''',
        (doctor['id'],),
    ).fetchall()
    recent_prescriptions = conn.execute(
        '''
        SELECT id, medicine_name, dosage, schedule, prescribed_date, prescription_status
        FROM prescriptions
        WHERE doctor_id = ?
        ORDER BY id DESC
        LIMIT 8
        ''',
        (doctor['id'],),
    ).fetchall()
    conn.close()
    return jsonify(
        {
            'success': True,
            'analytics': {
                'total_patients_assigned': total_patients,
                'total_appointments_today': appointments_today,
                'completed_consultations_count': completed_consultations,
                'pending_appointments': pending_appointments,
                'prescriptions_issued': prescriptions_issued,
                'lab_reports_pending_review': pending_lab_reviews,
                'emergency_cases_count': emergency_cases,
                'follow_up_patients_this_week': follow_up_week,
            },
            'recent_consultations': [dict(r) for r in recent_consults],
            'recent_prescriptions': [dict(r) for r in recent_prescriptions],
        }
    )


@app.route('/api/doctor/availability', methods=['GET'])
@login_required
@role_required('Doctor')
def doctor_availability_api():
    doctor = _get_current_doctor()
    if not doctor:
        return jsonify({'success': False, 'message': 'Doctor profile missing'}), 404
    conn = get_db_connection()
    rows = conn.execute(
        '''
        SELECT availability_id, available_day, shift, start_time, end_time, consultation_limit,
               slot_duration_minutes, leave_status, emergency_available
        FROM doctor_availability
        WHERE doctor_id = ?
        ORDER BY CASE available_day
            WHEN 'Monday' THEN 1 WHEN 'Tuesday' THEN 2 WHEN 'Wednesday' THEN 3
            WHEN 'Thursday' THEN 4 WHEN 'Friday' THEN 5 WHEN 'Saturday' THEN 6
            WHEN 'Sunday' THEN 7 ELSE 8 END
        ''',
        (doctor['id'],),
    ).fetchall()
    conn.close()
    return jsonify({'success': True, 'availability': [dict(r) for r in rows]})


@app.route('/api/doctor/consultations', methods=['GET', 'POST'])
@login_required
@role_required('Doctor')
def doctor_consultations_api():
    doctor = _get_current_doctor()
    if not doctor:
        return jsonify({'success': False, 'message': 'Doctor profile missing'}), 404
    conn = get_db_connection()
    if request.method == 'GET':
        patient_id = request.args.get('patient_id', type=int)
        where = ['doctor_id = ?']
        params = [doctor['id']]
        if patient_id:
            where.append('patient_id = ?')
            params.append(patient_id)
        rows = conn.execute(
            f'''
            SELECT consultation_id, patient_id, appointment_id, visit_date, symptoms, diagnosis, follow_up_date, consultation_status
            FROM consultations
            WHERE {' AND '.join(where)}
            ORDER BY visit_date DESC, id DESC
            LIMIT 100
            ''',
            params,
        ).fetchall()
        conn.close()
        return jsonify({'success': True, 'consultations': [dict(r) for r in rows]})

    data = request.get_json() or {}
    patient_id = data.get('patient_id')
    appointment_id = data.get('appointment_id')
    if not patient_id:
        conn.close()
        return jsonify({'success': False, 'message': 'patient_id is required'}), 400
    consultation_id = data.get('consultation_id') or f"CONS-DR{doctor['id']:03d}-{int(datetime.now().timestamp())}"
    exists = conn.execute('SELECT id,doctor_id,patient_id FROM consultations WHERE consultation_id = ?', (consultation_id,)).fetchone()
    if (exists and (exists['doctor_id'] != doctor['id'] or str(exists['patient_id']) != str(patient_id))) or not conn.execute(
        'SELECT 1 FROM patients WHERE id=? AND (assigned_doctor_id=? OR EXISTS(SELECT 1 FROM appointments WHERE doctor_id=? AND patient_id=patients.id AND id=?))',
        (patient_id,doctor['id'],doctor['id'],appointment_id)).fetchone() or (appointment_id and not conn.execute(
        'SELECT 1 FROM appointments WHERE id=? AND patient_id=? AND doctor_id=?',(appointment_id,patient_id,doctor['id'])).fetchone()):
        conn.close()
        return access.fail()
    payload = (
        patient_id,
        doctor['id'],
        appointment_id,
        (data.get('visit_date') or datetime.now().date().isoformat()),
        data.get('symptoms'),
        data.get('observations'),
        data.get('provisional_diagnosis'),
        data.get('diagnosis'),
        data.get('treatment_plan'),
        data.get('doctor_notes'),
        data.get('follow_up_date'),
        data.get('severity_level') or 'Moderate',
        data.get('consultation_status') or 'completed',
        datetime.now().isoformat(sep=' '),
        datetime.now().isoformat(sep=' '),
    )
    if exists:
        conn.execute(
            '''
            UPDATE consultations
            SET patient_id=?, doctor_id=?, appointment_id=?, visit_date=?, symptoms=?, observations=?,
                provisional_diagnosis=?, diagnosis=?, treatment_plan=?, doctor_notes=?, follow_up_date=?,
                severity_level=?, consultation_status=?, updated_at=?
            WHERE id=?
            ''',
            (
                patient_id, doctor['id'], appointment_id, payload[3], payload[4], payload[5], payload[6], payload[7], payload[8],
                payload[9], payload[10], payload[11], payload[12], datetime.now().isoformat(sep=' '), exists['id'],
            ),
        )
    else:
        conn.execute(
            '''
            INSERT INTO consultations(
                consultation_id, patient_id, doctor_id, appointment_id, visit_date, symptoms, observations,
                provisional_diagnosis, diagnosis, treatment_plan, doctor_notes, follow_up_date, severity_level,
                consultation_status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (consultation_id, *payload),
        )
    if appointment_id:
        conn.execute(
            'UPDATE appointments SET status = ?, notes = COALESCE(?, notes), ai_insight = ? WHERE id = ? AND doctor_id = ?',
            ('Completed', data.get('doctor_notes'), 'Consultation completed from doctor module', appointment_id, doctor['id']),
        )
    conn.commit()
    conn.close()
    return jsonify({'success': True, 'message': 'Consultation saved', 'consultation_id': consultation_id})


@app.route('/api/doctor/prescriptions', methods=['GET', 'POST', 'PUT'])
@login_required
@role_required('Doctor')
def doctor_prescriptions_api():
    doctor = _get_current_doctor()
    if not doctor:
        return jsonify({'success': False, 'message': 'Doctor profile missing'}), 404
    conn = get_db_connection()
    if request.method == 'GET':
        patient_id = request.args.get('patient_id', type=int)
        where = ['doctor_id = ?']
        params = [doctor['id']]
        if patient_id:
            where.append('patient_id = ?')
            params.append(patient_id)
        rows = conn.execute(
            f'''
            SELECT id AS prescription_id, patient_id, appointment_id, medicine_name, dosage, schedule,
                   frequency, timing, duration_days, remarks, prescribed_date, prescription_status
            FROM prescriptions
            WHERE {' AND '.join(where)}
            ORDER BY id DESC
            LIMIT 200
            ''',
            params,
        ).fetchall()
        conn.close()
        return jsonify({'success': True, 'prescriptions': [dict(r) for r in rows]})

    data = request.get_json() or {}
    if request.method == 'PUT':
        pid = data.get('prescription_id')
        if not pid:
            conn.close()
            return jsonify({'success': False, 'message': 'prescription_id is required'}), 400
        owned = conn.execute('SELECT id FROM prescriptions WHERE id = ? AND doctor_id = ?', (pid, doctor['id'])).fetchone()
        if not owned:
            conn.close()
            return jsonify({'success': False, 'message': 'Prescription not found'}), 404
        conn.execute(
            '''
            UPDATE prescriptions
            SET medicine_name=?, dosage=?, schedule=?, frequency=?, timing=?, duration_days=?,
                remarks=?, prescribed_date=?, prescription_status=?, status=?
            WHERE id = ?
            ''',
            (
                data.get('medicine_name'), data.get('dosage'), data.get('schedule'),
                data.get('frequency'), data.get('timing'), data.get('duration_days'),
                data.get('remarks'), data.get('prescribed_date') or datetime.now().date().isoformat(),
                data.get('prescription_status') or 'active', data.get('prescription_status') or 'active', pid,
            ),
        )
        conn.commit()
        conn.close()
        return jsonify({'success': True, 'message': 'Prescription updated'})

    required = ['patient_id', 'medicine_name', 'dosage']
    if any(not data.get(k) for k in required):
        conn.close()
        return jsonify({'success': False, 'message': 'patient_id, medicine_name, dosage are required'}), 400
    start = data.get('prescribed_date') or datetime.now().date().isoformat()
    end = (datetime.fromisoformat(start).date() + timedelta(days=int(data.get('duration_days') or 5))).isoformat()
    conn.execute(
        '''
        INSERT INTO prescriptions(
            patient_id, doctor_id, appointment_id, medicine_name, dosage, schedule, duration_days, instructions,
            refill_required, status, start_date, end_date, created_at, frequency, timing, remarks, prescribed_date, prescription_status
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        (
            data.get('patient_id'), doctor['id'], data.get('appointment_id'), data.get('medicine_name'),
            data.get('dosage'), data.get('schedule') or 'Twice daily', int(data.get('duration_days') or 5),
            data.get('instructions') or 'Take after food', data.get('prescription_status') or 'active',
            start, end, datetime.now().isoformat(sep=' '), data.get('frequency') or 'BD',
            data.get('timing') or 'After food', data.get('remarks') or '', start, data.get('prescription_status') or 'active',
        ),
    )
    conn.commit()
    conn.close()
    return jsonify({'success': True, 'message': 'Prescription added'})


@app.route('/api/doctor/emergency-cases', methods=['GET', 'PUT'])
@login_required
@role_required('Doctor')
def doctor_emergency_cases_api():
    doctor = _get_current_doctor()
    if not doctor:
        return jsonify({'success': False, 'message': 'Doctor profile missing'}), 404
    conn = get_db_connection()
    if request.method == 'GET':
        rows = conn.execute(
            '''
            SELECT e.id, e.emergency_id, e.patient_id, p.full_name AS patient_name, e.case_type, e.severity, e.arrival_time,
                   e.status, e.emergency_notes, e.action_taken, e.admission_required
            FROM emergency_cases e
            JOIN patients p ON p.id = e.patient_id
            WHERE e.doctor_id = ?
            ORDER BY e.arrival_time DESC, e.id DESC
            LIMIT 100
            ''',
            (doctor['id'],),
        ).fetchall()
        conn.close()
        return jsonify({'success': True, 'cases': [dict(r) for r in rows]})

    data = request.get_json() or {}
    case_id = data.get('emergency_id')
    if not case_id:
        conn.close()
        return jsonify({'success': False, 'message': 'emergency_id is required'}), 400
    row = conn.execute('SELECT id FROM emergency_cases WHERE emergency_id = ? AND doctor_id = ?', (case_id, doctor['id'])).fetchone()
    if not row:
        conn.close()
        return jsonify({'success': False, 'message': 'Emergency case not found'}), 404
    status = data.get('status') or 'In Progress'
    resolved_at = datetime.now().isoformat(sep=' ') if status == 'Resolved' else None
    conn.execute(
        '''
        UPDATE emergency_cases
        SET status=?, emergency_notes=COALESCE(?, emergency_notes), action_taken=COALESCE(?, action_taken),
            admission_required=COALESCE(?, admission_required), resolved_at=?, updated_at=?
        WHERE id=?
        ''',
        (
            status, data.get('emergency_notes'), data.get('action_taken'),
            data.get('admission_required'), resolved_at, datetime.now().isoformat(sep=' '), row['id'],
        ),
    )
    conn.commit()
    conn.close()
    return jsonify({'success': True, 'message': 'Emergency case updated'})


@app.route('/api/doctor/lab-request', methods=['POST'])
@login_required
@role_required('Doctor')
def doctor_create_lab_request_api():
    doctor = _get_current_doctor()
    if not doctor:
        return jsonify({'success': False, 'message': 'Doctor profile missing'}), 404
    data = request.get_json() or {}
    patient_id = data.get('patient_id')
    test_type = (data.get('test_name') or data.get('test_type') or '').strip()
    if not patient_id or not test_type:
        return jsonify({'success': False, 'message': 'patient_id and test_name are required'}), 400
    result = create_lab_request(
        patient_id=patient_id,
        test_type=test_type,
        doctor_id=doctor['id'],
        requested_by_role='Doctor',
        requested_by_user_id=session.get('user_id'),
        priority=data.get('priority') or 'Normal',
        appointment_id=data.get('appointment_id'),
    )
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/doctor/lab-reports', methods=['GET', 'PUT'])
@login_required
@role_required('Doctor')
def doctor_lab_reports_api():
    doctor = _get_current_doctor()
    if not doctor:
        return jsonify({'success': False, 'message': 'Doctor profile missing'}), 404
    conn = get_db_connection()
    if request.method == 'GET':
        rows = conn.execute(
            '''
            SELECT lr.id, lr.report_number, lt.patient_name, lt.test_name, COALESCE(lr.report_status, lt.status) AS report_status,
                   COALESCE(lr.reviewed_by_doctor, 0) AS reviewed_by_doctor, lr.doctor_comment, lr.generated_at
            FROM lab_reports lr
            JOIN lab_tests lt ON lt.id = lr.lab_test_id
            WHERE lt.doctor_id = ?
            ORDER BY lr.id DESC
            LIMIT 100
            ''',
            (doctor['id'],),
        ).fetchall()
        conn.close()
        return jsonify({'success': True, 'reports': [dict(r) for r in rows]})
    data = request.get_json() or {}
    report_id = data.get('report_id')
    if not report_id:
        conn.close()
        return jsonify({'success': False, 'message': 'report_id is required'}), 400
    row = conn.execute(
        '''
        SELECT lr.id
        FROM lab_reports lr
        JOIN lab_tests lt ON lt.id = lr.lab_test_id
        WHERE lr.id = ? AND lt.doctor_id = ?
        ''',
        (report_id, doctor['id']),
    ).fetchone()
    if not row:
        conn.close()
        return jsonify({'success': False, 'message': 'Report not found'}), 404
    conn.execute(
        'UPDATE lab_reports SET reviewed_by_doctor = 1, doctor_comment = ?, report_status = ?, uploaded_at = ? WHERE id = ?',
        (data.get('doctor_comment') or 'Reviewed by doctor', 'reviewed', datetime.now().isoformat(sep=' '), report_id),
    )
    conn.commit()
    conn.close()
    return jsonify({'success': True, 'message': 'Lab report marked reviewed'})


@app.route('/api/doctor/appointments/<int:appointment_id>/status', methods=['PUT'])
@login_required
@role_required('Doctor')
def doctor_update_appointment_status_api(appointment_id):
    data = request.get_json()
    status = data.get('status', '').strip()
    notes = data.get('notes', '').strip()
    allowed_status = {'Booked', 'Completed', 'Cancelled', 'No-Show', 'Rescheduled', 'In-Progress', 'Scheduled'}
    if status not in allowed_status:
        return jsonify({'success': False, 'message': 'Invalid status value'}), 400
    try:
        conn = get_db_connection()
        doctor = conn.execute('SELECT id FROM doctors WHERE user_id = ?', (session.get('user_id'),)).fetchone()
        if not doctor:
            conn.close()
            return jsonify({'success': False, 'message': 'Doctor profile missing'}), 404
        appointment = conn.execute(
            'SELECT id FROM appointments WHERE id = ? AND doctor_id = ?',
            (appointment_id, doctor['id']),
        ).fetchone()
        if not appointment:
            conn.close()
            return jsonify({'success': False, 'message': 'Appointment not found'}), 404
        mapped_status = {'Scheduled': 'Booked', 'In-Progress': 'Booked'}.get(status, status)
        if status == 'In-Progress':
            conn.execute("""INSERT INTO appointment_tracking(visit,attendance,started) VALUES(?,'present',?)
                ON CONFLICT(visit) DO UPDATE SET attendance='present',started=excluded.started""",
                         (appointment_id, str(appointment_ops.now())))
        conn.execute(
            '''
            UPDATE appointments
            SET status = ?, notes = ?, ai_insight = ?
            WHERE id = ?
            ''',
            (mapped_status, notes, f'Updated manually by doctor to {mapped_status}', appointment_id),
        )
        if mapped_status == 'Completed':
            patient_row = conn.execute('SELECT patient_id FROM appointments WHERE id = ?', (appointment_id,)).fetchone()
            if patient_row:
                cons_id = f"CONS-APT-{appointment_id}"
                cons_exists = conn.execute('SELECT id FROM consultations WHERE consultation_id = ?', (cons_id,)).fetchone()
                if not cons_exists:
                    conn.execute(
                        '''
                        INSERT INTO consultations(
                            consultation_id, patient_id, doctor_id, appointment_id, visit_date, symptoms, observations,
                            provisional_diagnosis, diagnosis, treatment_plan, doctor_notes, follow_up_date,
                            severity_level, consultation_status, created_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'completed', ?, ?)
                        ''',
                        (
                            cons_id,
                            patient_row['patient_id'],
                            doctor['id'],
                            appointment_id,
                            datetime.now().date().isoformat(),
                            'Consultation completed',
                            'Reviewed in doctor dashboard',
                            'Clinical review',
                            notes or 'Diagnosis updated',
                            'Continue medicines and follow-up',
                            notes or 'Consultation complete.',
                            (datetime.now().date() + timedelta(days=7)).isoformat(),
                            'Moderate',
                            datetime.now().isoformat(sep=' '),
                            datetime.now().isoformat(sep=' '),
                        ),
                    )
        conn.commit()
        conn.close()
        return jsonify({'success': True, 'message': 'Appointment updated'})
    except Exception as e:
        return access.fail('Unable to process request.', 500)


@app.route('/api/inventory/expiry-alerts', methods=['GET'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def inventory_expiry_alerts_api():
    days = request.args.get('days', default=30, type=int)
    return jsonify({'success': True, 'alerts': get_expiry_alerts(days=days)})


@app.route('/api/inventory/reorders', methods=['GET'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def inventory_reorders_api():
    status = request.args.get('status', default='Pending', type=str)
    return jsonify({'success': True, 'requests': get_reorder_requests(status=status)})


@app.route('/api/inventory/reorders/<int:item_id>/create', methods=['POST'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def inventory_reorder_create_api(item_id):
    data = request.get_json() or {}
    if data.get('force'):
        return jsonify({'success': False, 'message': 'Force create not supported without threshold breach.'}), 400
    result = create_reorder_request(item_id, requested_by_user_id=session.get('user_id'), source='manual')
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/inventory/transfers', methods=['POST'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def inventory_transfer_api():
    data = request.get_json() or {}
    result = create_stock_transfer(
        item_id=int(data.get('item_id')),
        from_location_id=int(data.get('from_location_id')),
        to_location_id=int(data.get('to_location_id')),
        quantity=int(data.get('quantity')),
        actor_user_id=session.get('user_id'),
        actor_role=session.get('role'),
        note=(data.get('note') or '').strip(),
    )
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/inventory/locations', methods=['GET'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def inventory_locations_api():
    item_id = request.args.get('item_id', type=int)
    return jsonify({'success': True, 'stocks': get_location_stock(item_id=item_id)})


@app.route('/api/inventory/suppliers/summary', methods=['GET'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def inventory_supplier_summary_api():
    return jsonify({'success': True, 'suppliers': get_supplier_summary()})


@app.route('/api/inventory/usage-analytics', methods=['GET'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def inventory_usage_analytics_api():
    days = request.args.get('days', default=30, type=int)
    data = get_usage_analytics(days=days)
    return jsonify({'success': True, **data})


@app.route('/api/inventory/demand-prediction', methods=['GET'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def inventory_demand_prediction_api():
    days = request.args.get('days', default=60, type=int)
    return jsonify({'success': True, 'predictions': predict_inventory_demand(days=days)})


@app.route('/api/inventory/audit-logs', methods=['GET'])
@login_required
@role_required('Administrator', 'Inventory Staff')
def inventory_audit_logs_api():
    limit = request.args.get('limit', default=300, type=int)
    return jsonify({'success': True, 'logs': get_inventory_transactions(limit=limit)})


@app.route('/api/inventory/prescription-check', methods=['GET'])
@login_required
@role_required('Administrator', 'Inventory Staff', 'Doctor')
def inventory_prescription_check_api():
    medicine = request.args.get('medicine', '').strip()
    qty = request.args.get('qty', default=1, type=int)
    if not medicine:
        return jsonify({'success': False, 'message': 'medicine is required'}), 400
    out = check_stock_for_medicine(medicine, required_qty=qty)
    return jsonify({'success': True, **out})


@app.route('/api/inventory/prescription-issue', methods=['POST'])
@login_required
@role_required('Administrator', 'Inventory Staff', 'Doctor')
def inventory_prescription_issue_api():
    data = request.get_json() or {}
    medicine = (data.get('medicine_name') or '').strip()
    qty = int(data.get('quantity', 1))
    patient_id = data.get('patient_id')
    department_id = data.get('department_id')
    if not medicine:
        return jsonify({'success': False, 'message': 'medicine_name is required'}), 400
    result = issue_medicine_from_prescription(
        medicine_name=medicine,
        quantity=qty,
        patient_id=patient_id,
        department_id=department_id,
        actor_user_id=session.get('user_id'),
    )
    return jsonify(result), (200 if result.get('success') else 400)

@app.route('/api/admin/doctors', methods=['GET'])
@login_required
@role_required('Administrator')
def admin_doctors_api():
    rows = list_doctors_with_load(query=request.args.get('q', '').strip())
    return jsonify(rows)

@app.route('/api/admin/patients', methods=['GET'])
@login_required
@role_required('Administrator')
def admin_patients_api():
    q = request.args.get('q', '').strip()
    if q:
        return jsonify(search_patients_admin(q))
    conn = get_db_connection()
    rows = conn.execute(
        '''
        SELECT p.patient_id, p.full_name, p.age, p.gender, p.status, p.city, d.full_name AS doctor_name, dep.name AS department_name
        FROM patients p
        LEFT JOIN doctors d ON d.id = p.assigned_doctor_id
        LEFT JOIN departments dep ON dep.id = p.assigned_department_id
        ORDER BY p.registration_date DESC
        LIMIT 300
        '''
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/admin/lab-staff', methods=['GET'])
@login_required
@role_required('Administrator')
def admin_lab_staff_api():
    conn = get_db_connection()
    rows = conn.execute(
        '''
        SELECT staff_code, full_name, phone, email, qualification, shift_start, shift_end
        FROM lab_staff
        ORDER BY full_name
        '''
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route('/api/admin/suppliers', methods=['GET'])
@login_required
@role_required('Administrator')
def admin_suppliers_api():
    conn = get_db_connection()
    rows = conn.execute(
        '''
        SELECT supplier_code, supplier_name, contact_person, phone, email, city
        FROM suppliers
        ORDER BY supplier_name
        '''
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route('/api/admin/lab-overview', methods=['GET'])
@login_required
@role_required('Administrator')
def admin_lab_overview_api():
    return jsonify({'success': True, **get_admin_lab_overview()})


@app.route('/api/admin/analytics', methods=['GET'])
@login_required
@role_required('Administrator')
def admin_analytics_api():
    return jsonify({'success': True, **get_admin_analytics(), 'lab_performance': get_lab_performance_metrics()})


@app.route('/api/admin/users', methods=['GET', 'POST'])
@login_required
@role_required('Administrator')
def admin_users_api():
    if request.method == 'GET':
        rows = list_users(
            query=request.args.get('q', '').strip(),
            role=request.args.get('role', '').strip(),
            is_active=request.args.get('is_active', '').strip(),
        )
        return jsonify({'success': True, 'users': rows})

    data = request.get_json() or {}
    username = (data.get('username') or '').strip()
    password = (data.get('password') or '').strip()
    email = (data.get('email') or '').strip()
    role = (data.get('role') or '').strip()
    full_name = (data.get('full_name') or '').strip()
    contact = (data.get('contact') or '').strip()
    allowed_roles = set(access.MODULES)
    if not username or not password or not email or role not in allowed_roles or not full_name:
        return jsonify({'success': False, 'message': 'username, password, email, full_name and valid role are required'}), 400

    conn = get_db_connection()
    existing = conn.execute(
        'SELECT id FROM users WHERE lower(username) = ? OR lower(email) = ?',
        (username.lower(), email.lower()),
    ).fetchone()
    if existing:
        conn.close()
        return jsonify({'success': False, 'message': 'Duplicate user: username/email already exists'}), 400
    cur = conn.execute(
        '''
        INSERT INTO users(username, password, email, role, full_name, contact, is_active, last_active)
        VALUES (?, ?, ?, ?, ?, ?, 1, ?)
        ''',
        (username, generate_password_hash(password), email, role, full_name, contact, datetime.now().isoformat(sep=' ')),
    )
    uid = cur.lastrowid
    conn.commit()
    conn.close()
    log_admin_action(session.get('user_id'), 'USER_CREATED', 'users', uid, f'role={role}')
    return jsonify({'success': True, 'message': 'User created', 'user_id': uid})


@app.route('/api/admin/users/<int:user_id>/status', methods=['PUT'])
@login_required
@role_required('Administrator')
def admin_user_status_api(user_id):
    data = request.get_json() or {}
    is_active = bool(int(data.get('is_active', 1)))
    result = update_user_status(user_id, is_active, admin_user_id=session.get('user_id'))
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/admin/users/<int:user_id>/role', methods=['PUT'])
@login_required
@role_required('Administrator')
def admin_user_role_api(user_id):
    data = request.get_json() or {}
    result = update_user_role(user_id, (data.get('role') or '').strip(), admin_user_id=session.get('user_id'))
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/admin/users/<int:user_id>', methods=['DELETE'])
@login_required
@role_required('Administrator')
def admin_user_delete_api(user_id):
    result = delete_user(user_id, admin_user_id=session.get('user_id'))
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/admin/departments', methods=['GET', 'POST'])
@login_required
@role_required('Administrator')
def admin_departments_api():
    if request.method == 'GET':
        return jsonify({'success': True, 'departments': list_department_stats()})

    data = request.get_json() or {}
    result = create_department(
        department_code=(data.get('department_code') or '').strip(),
        name=(data.get('name') or '').strip(),
        floor=(data.get('floor') or '').strip(),
        extension=(data.get('extension') or '').strip(),
        description=(data.get('description') or '').strip(),
        admin_user_id=session.get('user_id'),
    )
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/admin/departments/<int:dep_id>', methods=['PUT', 'DELETE'])
@login_required
@role_required('Administrator')
def admin_department_update_api(dep_id):
    if request.method == 'DELETE':
        result = delete_department(dep_id, admin_user_id=session.get('user_id'))
        return jsonify(result), (200 if result.get('success') else 400)
    data = request.get_json() or {}
    result = update_department(
        dep_id,
        name=data.get('name'),
        floor=data.get('floor'),
        extension=data.get('extension'),
        description=data.get('description'),
        admin_user_id=session.get('user_id'),
    )
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/admin/doctors/workload', methods=['GET'])
@login_required
@role_required('Administrator')
def admin_doctors_workload_api():
    rows = list_doctors_with_load(query=request.args.get('q', '').strip())
    return jsonify({'success': True, 'doctors': rows})


@app.route('/api/admin/doctors/<int:doctor_id>/shift', methods=['PUT'])
@login_required
@role_required('Administrator')
def admin_doctor_shift_api(doctor_id):
    data = request.get_json() or {}
    result = update_doctor_shift(
        doctor_id=doctor_id,
        shift_start=(data.get('shift_start') or '').strip() or None,
        shift_end=(data.get('shift_end') or '').strip() or None,
        availability_status=(data.get('availability_status') or '').strip() or None,
        admin_user_id=session.get('user_id'),
    )
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/admin/appointments', methods=['GET'])
@login_required
@role_required('Administrator')
def admin_appointments_api():
    rows = list_appointments_for_admin(
        {
            'doctor': request.args.get('doctor', '').strip(),
            'patient': request.args.get('patient', '').strip(),
            'department': request.args.get('department', '').strip(),
            'date': request.args.get('date', '').strip(),
            'status': request.args.get('status', '').strip(),
        }
    )
    return jsonify({'success': True, 'appointments': rows})


@app.route('/api/admin/appointments/<int:appointment_id>', methods=['PUT'])
@login_required
@role_required('Administrator')
def admin_appointment_update_api(appointment_id):
    data = request.get_json() or {}
    result = admin_update_appointment(
        appointment_id=appointment_id,
        status=(data.get('status') or '').strip() or None,
        appointment_date=(data.get('appointment_date') or '').strip() or None,
        appointment_time=(data.get('appointment_time') or '').strip() or None,
        notes=(data.get('notes') or '').strip(),
        admin_user_id=session.get('user_id'),
    )
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/admin/patients/search', methods=['GET'])
@login_required
@role_required('Administrator')
def admin_patient_search_api():
    q = request.args.get('q', '').strip()
    rows = search_patients_admin(q)
    return jsonify({'success': True, 'patients': rows})

@app.route('/api/lab/queue', methods=['GET'])
@login_required
@role_required('Lab', 'Administrator')
def lab_queue_api():
    filter_key = request.args.get('filter', 'all')
    today_only = request.args.get('today') == '1'
    query = request.args.get('q', '').strip()
    department = request.args.get('department', '').strip() or None
    test_type = request.args.get('test_type', '').strip() or None
    date_from = request.args.get('date_from', '').strip() or None
    date_to = request.args.get('date_to', '').strip() or None
    rows = list_lab_requests(
        role=session.get('role'),
        user_id=session.get('user_id'),
        filter_key=filter_key,
        query=query,
        today_only=today_only,
        department=department,
        test_type=test_type,
        date_from=date_from,
        date_to=date_to,
    )
    return jsonify(rows)


@app.route('/api/lab/summary', methods=['GET'])
@login_required
@role_required('Lab', 'Administrator')
def lab_summary_api():
    summary = get_lab_queue_summary(role=session.get('role'), user_id=session.get('user_id'))
    return jsonify({'success': True, **summary})


@app.route('/api/lab/workload', methods=['GET'])
@login_required
@role_required('Lab', 'Administrator')
def lab_workload_api():
    return jsonify({'success': True, 'workload': get_lab_staff_workload()})


@app.route('/api/lab/critical-alerts', methods=['GET'])
@login_required
@role_required('Lab', 'Administrator', 'Doctor')
def lab_critical_alerts_api():
    rows = get_critical_alerts(today_only=request.args.get('today') == '1', unread_only=request.args.get('unread') == '1')
    if session['role']=='Doctor':
        doctor=_get_current_doctor()
        rows=[r for r in rows if doctor and r['doctor_id']==doctor['id']]
    return jsonify({'success': True, 'alerts': rows})


@app.route('/api/lab/performance', methods=['GET'])
@login_required
@role_required('Lab', 'Administrator')
def lab_performance_api():
    return jsonify({'success': True, 'metrics': get_lab_performance_metrics()})


@app.route('/api/lab/low-stock', methods=['GET'])
@login_required
@role_required('Lab', 'Administrator')
def lab_low_stock_api():
    return jsonify({'success': True, 'items': get_low_stock_lab_items()})


@app.route('/api/lab/patient-history/<int:patient_id>', methods=['GET'])
@login_required
@role_required('Lab', 'Administrator', 'Doctor', 'Patient')
def lab_patient_history_api(patient_id):
    if session.get('role') == 'Patient':
        patient = _get_current_patient()
        if not patient or patient['id'] != patient_id:
            return jsonify({'success': False, 'message': 'Access denied'}), 403
    return jsonify({'success': True, 'history': get_patient_medical_history(patient_id)})


@app.route('/api/lab/trends/<int:patient_id>', methods=['GET'])
@login_required
@role_required('Lab', 'Administrator', 'Doctor', 'Patient')
def lab_trends_api(patient_id):
    if session.get('role') == 'Patient':
        patient = _get_current_patient()
        if not patient or patient['id'] != patient_id:
            return jsonify({'success': False, 'message': 'Access denied'}), 403
    parameter = request.args.get('parameter', '').strip() or None
    return jsonify({'success': True, 'trends': get_result_trends(patient_id, parameter_name=parameter)})


@app.route('/api/lab/tests/<int:test_id>/insights', methods=['POST'])
@login_required
@role_required('Lab', 'Administrator')
def lab_generate_insights_api(test_id):
    result = analyze_diagnostic_insights(test_id, actor_user_id=session.get('user_id'), actor_role=session.get('role'))
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/lab/slots', methods=['POST', 'PUT', 'DELETE'])
@login_required
@role_required('Lab', 'Administrator', 'Doctor')
def lab_slot_actions_api():
    data = request.get_json() or {}
    if request.method == 'POST':
        result = book_lab_slot(
            patient_id=data.get('patient_id'),
            slot_date=data.get('slot_date'),
            slot_time=data.get('slot_time'),
            lab_room=data.get('lab_room') or 'LAB-COUNTER-1',
            actor_user_id=session.get('user_id'),
            actor_role=session.get('role'),
            lab_test_request_id=data.get('lab_test_request_id'),
            doctor_id=data.get('doctor_id'),
        )
        return jsonify(result), (200 if result.get('success') else 400)
    if request.method == 'PUT':
        result = reschedule_lab_slot(
            appointment_ref=data.get('appointment_ref'),
            slot_date=data.get('slot_date'),
            slot_time=data.get('slot_time'),
            lab_room=data.get('lab_room') or 'LAB-COUNTER-1',
            actor_user_id=session.get('user_id'),
            actor_role=session.get('role'),
        )
        return jsonify(result), (200 if result.get('success') else 400)
    result = cancel_lab_slot(
        appointment_ref=data.get('appointment_ref'),
        actor_user_id=session.get('user_id'),
        actor_role=session.get('role'),
    )
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/lab/packages/create', methods=['POST'])
@login_required
@role_required('Lab', 'Administrator', 'Doctor')
def lab_create_package_api():
    data = request.get_json() or {}
    result = create_test_package(
        patient_id=data.get('patient_id'),
        package_code=(data.get('package_code') or '').strip(),
        doctor_id=data.get('doctor_id'),
        requested_by_role=session.get('role'),
        requested_by_user_id=session.get('user_id'),
    )
    return jsonify(result), (200 if result.get('success') else 400)

@app.route('/api/lab/tests/<int:test_id>/sample-collected', methods=['POST'])
@login_required
@role_required('Lab', 'Administrator')
def lab_mark_sample_collected_api(test_id):
    result = update_lab_request_status(
        request_id=test_id,
        target_status='Sample Collected',
        updated_by_role=session.get('role'),
        updated_by_user_id=session.get('user_id'),
        note='Sample collected manually from dashboard',
    )
    return jsonify(result), (200 if result.get('success') else 400)

@app.route('/api/lab/tests/<int:test_id>/report-ready', methods=['POST'])
@login_required
@role_required('Lab', 'Administrator')
def lab_mark_report_ready_api(test_id):
    result = update_lab_request_status(
        request_id=test_id,
        target_status='Report Ready',
        updated_by_role=session.get('role'),
        updated_by_user_id=session.get('user_id'),
        note='Report marked ready manually from dashboard',
    )
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/lab/tests/<int:test_id>/status', methods=['PUT'])
@login_required
@role_required('Lab', 'Administrator')
def lab_update_status_api(test_id):
    data = request.get_json() or {}
    target_status = (data.get('status') or '').strip()
    note = (data.get('note') or '').strip()
    result = update_lab_request_status(
        request_id=test_id,
        target_status=target_status,
        updated_by_role=session.get('role'),
        updated_by_user_id=session.get('user_id'),
        note=note,
    )
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/lab/tests/<int:test_id>/results', methods=['GET', 'POST'])
@login_required
@role_required('Lab', 'Administrator')
def lab_test_results_api(test_id):
    if request.method == 'GET':
        rows = get_lab_request_results(test_id)
        return jsonify({'success': True, 'results': rows})

    data = request.get_json() or {}
    results = data.get('results') or []
    observations = (data.get('observations') or '').strip()
    result = save_lab_test_results(
        request_id=test_id,
        results=results,
        observations=observations,
        updated_by_role=session.get('role'),
        updated_by_user_id=session.get('user_id'),
    )
    return jsonify(result), (200 if result.get('success') else 400)


@app.route('/api/lab/tests/<int:test_id>/history', methods=['GET'])
@login_required
@role_required('Lab', 'Administrator')
def lab_test_history_api(test_id):
    rows = get_lab_request_history(test_id)
    return jsonify({'success': True, 'history': rows})


@app.route('/api/lab/tests/<int:test_id>/report-history', methods=['GET'])
@login_required
@role_required('Lab', 'Administrator', 'Doctor')
def lab_test_report_history_api(test_id):
    conn = get_db_connection()
    rows = conn.execute(
        '''
        SELECT version_id, version_number, edited_by_role, change_reason, created_at
        FROM lab_report_versions
        WHERE lab_test_request_id = ?
        ORDER BY version_number DESC, id DESC
        ''',
        (test_id,),
    ).fetchall()
    conn.close()
    return jsonify({'success': True, 'versions': [dict(r) for r in rows]})


@app.route('/api/lab/tests/<int:test_id>/reopen', methods=['POST'])
@login_required
@role_required('Lab', 'Administrator')
def lab_test_reopen_api(test_id):
    data = request.get_json() or {}
    note = (data.get('note') or '').strip()
    result = reopen_lab_report(
        request_id=test_id,
        updated_by_role=session.get('role'),
        updated_by_user_id=session.get('user_id'),
        note=note,
    )
    return jsonify(result), (200 if result.get('success') else 400)

@app.route('/api/diagnostics/tests', methods=['GET'])
@login_required
def get_tests():
    role = session.get('role')
    user_id = session.get('user_id')
    tests = get_all_lab_tests(role=role, user_id=user_id)
    return jsonify([dict(t) for t in tests])

@app.route('/api/diagnostics/stats', methods=['GET'])
@login_required
def diagnostic_stats():
    role = session.get('role')
    user_id = session.get('user_id')
    stats = get_diagnostic_stats(role=role, user_id=user_id)
    return jsonify(stats)

@app.route('/api/diagnostics/add', methods=['POST'])
@login_required
@role_required('Doctor', 'Administrator')
def add_test():
    data = request.get_json()
    doctor_id = None
    if session.get('role') == 'Doctor':
        conn = get_db_connection()
        doctor = conn.execute('SELECT id FROM doctors WHERE user_id = ?', (session.get('user_id'),)).fetchone()
        conn.close()
        if doctor:
            doctor_id = doctor['id']

    result = create_lab_request(
        patient_id=data['patient_id'],
        test_type=data['test_type'],
        doctor_id=doctor_id,
        requested_by_role=session.get('role'),
        requested_by_user_id=session.get('user_id'),
        priority=data.get('priority', 'Normal'),
        appointment_id=data.get('appointment_id'),
    )
    return jsonify(result)

@app.route('/api/diagnostics/update', methods=['POST'])
@login_required
@role_required('Doctor', 'Administrator')
def update_test():
    data = request.get_json()
    result = update_test_status(
        data['test_id'],
        data['status'],
        data['flags'],
        data['ai_analysis'],
        data['confidence']
    )
    return jsonify(result)

@app.route('/api/diagnostics/upload', methods=['POST'])
@login_required
def upload_report_api():
    data = request.get_json()
    if not str(data.get('report_content') or '').strip():
        return access.fail('Enter report content.',400)
    result = enter_lab_result(
        request_id=data['test_id'],
        report_content=data.get('report_content', ''),
        remarks='Critical review advised.' if data.get('is_critical', False) else 'Report entered from dashboard.',
        updated_by_role=session.get('role') or 'Lab',
        updated_by_user_id=session.get('user_id'),
    )
    return jsonify(result)

@app.route('/api/diagnostics/create', methods=['POST'])
@login_required
@role_required('Doctor', 'Administrator')
def create_lab_test():
    data = request.get_json()
    doctor_id = None
    if session.get('role') == 'Doctor':
        conn = get_db_connection()
        doctor = conn.execute('SELECT id FROM doctors WHERE user_id = ?', (session.get('user_id'),)).fetchone()
        conn.close()
        if doctor:
            doctor_id = doctor['id']
    result = create_lab_request(
        patient_id=data['patient_id'],
        test_type=data['test_type'],
        doctor_id=doctor_id,
        requested_by_role=session.get('role'),
        requested_by_user_id=session.get('user_id'),
        priority=data.get('priority', 'Normal'),
        appointment_id=data.get('appointment_id'),
    )
    return jsonify(result)

@app.route('/api/diagnostics/<int:test_id>/update', methods=['PUT'])
@login_required
@role_required('Doctor', 'Administrator')
def update_lab_test_status(test_id):
    data = request.get_json()
    result = update_test_status(
        test_id,
        data.get('status', ''),
        data.get('flags', 'Normal'),
        data.get('ai_analysis', ''),
        data.get('confidence', 90),
    )
    return jsonify(result), (200 if result.get('success') else 400)

@app.route('/api/diagnostics/report/<int:test_id>', methods=['GET'])
@login_required
def get_report(test_id):
    report = generate_report(test_id)
    if report:
        return jsonify(report)
    return jsonify({'error': 'Report not found'}), 404

@app.route('/api/user-role')
@login_required
def get_user_role():
    return jsonify({'role': session.get('role')})

@app.route('/api/chatbot', methods=['POST'])
@login_required
def chatbot():
    data = request.get_json() or {}
    query = (data.get('query') or data.get('message') or '').strip()
    agent_type = (data.get('agent_type') or '').strip().lower()
    role = session.get('role')
    user_id = session.get('user_id')
    role_map = {
        'appointment': role,
        'inventory': 'Administrator',
        'patient_flow': 'patient_flow',
        'diagnostic': 'diagnostic',
        'lab': 'Lab',
    }
    forced_role = role_map.get(agent_type, role)
    access_map = {
        'Patient': {'Patient', 'diagnostic'},
        'Doctor': {'Doctor', 'patient_flow', 'diagnostic'},
        'Administrator': {'Administrator', 'admin', 'patient_flow', 'diagnostic', 'Lab', 'lab'},
        'Lab': {'Lab', 'lab', 'diagnostic'},
    }
    if forced_role not in access_map.get(role, {role}):
        return jsonify({'success': False, 'message': 'Access denied', 'reply_type': 'text', 'reply': 'Access denied'}), 403
    if role == 'Patient' and forced_role == 'Patient':
        return appointment_dialog.route(_patient_turn)
    result = process_chatbot_message(role=role, user_id=user_id, message=query, forced_role=forced_role)
    return jsonify(result)

@app.route('/api/chat', methods=['POST'])
@login_required
def chat_api():
    if session.get('role') == 'Patient':
        return appointment_dialog.route(_patient_turn)
    data = request.get_json(silent=True) or {}
    message = (data.get('message') or '').strip()
    role = session.get('role')
    user_id = session.get('user_id')
    if not message:
        return jsonify({
            'success': False,
            'message': 'Please enter a message.',
            'reply_type': 'text',
            'reply': 'Please enter a message.',
            'table': {'columns': [], 'rows': []},
            'next_action': None,
            'requires_input': False,
            'missing_fields': [],
            'updated_dashboard': False,
        }), 400
    result = process_chatbot_message(role=role, user_id=user_id, message=message)
    return jsonify(result)


@app.route('/api/role-chatbot', methods=['POST'])
@login_required
def role_chatbot_api():
    if session.get('role')=='Patient':
        return appointment_dialog.route(_patient_turn)
    data = request.get_json(silent=True) or {}
    message = (data.get('message') or '').strip()
    role = session.get('role')
    user_id = session.get('user_id')
    agent_result = appointment_api.agent_chat(message)
    if agent_result is not None:
        return jsonify(agent_result)
    if not message:
        return jsonify({
            'success': False,
            'message': 'Please enter a message.',
            'reply_type': 'text',
            'reply': 'Please enter a message.',
            'table': {'columns': [], 'rows': []},
            'next_action': None,
            'requires_input': False,
            'missing_fields': [],
            'updated_dashboard': False,
        }), 400
    result = process_chatbot_message(role=role, user_id=user_id, message=message)
    result = attach_table_to_chat_payload(result)
    if role == 'Patient':
        patient = _get_current_patient()
        if patient:
            session_id = _ensure_chat_session_id()
            save_chat_message(
                patient['id'],
                'user',
                message,
                message_type='text',
                ui_payload=None,
                session_id=session_id,
            )
            save_chat_message(
                patient['id'],
                'assistant',
                result.get('response', ''),
                message_type=(result.get('ui') or {}).get('type', 'text'),
                ui_payload=result.get('ui'),
                session_id=session_id,
            )
    elif role == 'Lab':
        # Lab assistant chat history must not persist across refresh.
        pass
    else:
        session_id = _ensure_role_chat_session_id()
        save_role_chat_message(
            user_id=user_id,
            role=role,
            speaker='user',
            message=message,
            message_type='text',
            ui_payload=None,
            session_id=session_id,
        )
        save_role_chat_message(
            user_id=user_id,
            role=role,
            speaker='assistant',
            message=result.get('response', ''),
            message_type=(result.get('ui') or {}).get('type', 'text'),
            ui_payload=result.get('ui'),
            session_id=session_id,
        )
    return jsonify(result)


def _chat_role_handler(forced_role):
    current_role = session.get('role')
    allow = {
        'patient': {'Patient'},
        'doctor': {'Doctor'},
        'admin': {'Administrator'},
        'lab': {'Lab', 'Administrator'},
        'patient_flow': {'Administrator', 'Doctor'},
        'diagnostic': {'Patient', 'Doctor', 'Lab', 'Administrator'},
    }
    if current_role not in allow.get(forced_role, set()):
        return jsonify({'success': False, 'message': 'Access denied', 'reply_type': 'text', 'reply': 'Access denied'}), 403
    data = request.get_json() or {}
    message = (data.get('message') or data.get('query') or '').strip()
    agent_result = appointment_api.agent_chat(message)
    if agent_result is not None:
        return jsonify(agent_result)
    if not message:
        return jsonify({'success': False, 'message': 'Please enter a message.', 'reply_type': 'text', 'reply': 'Please enter a message.'}), 400
    result = process_chatbot_message(
        role=session.get('role'),
        user_id=session.get('user_id'),
        message=message,
        forced_role=forced_role,
    )
    result = attach_table_to_chat_payload(result)
    return jsonify(result)


@app.after_request
def remember_patient_workflow(response):
    # Booking and selection branches return before the general conversation handler.
    if (getattr(g,'patient_dialog',False) and session.get('role')=='Patient'
            and not getattr(g,'patient_history_managed',False) and response.status_code==200):
        try:
            patient=_get_current_patient()
            payload=response.get_json(silent=True) or {}
            incoming=request.get_json(silent=True) or {}
            message=incoming.get('message') or incoming.get('query')
            if patient and message and payload.get('reply'):
                sid=_ensure_chat_session_id()
                table=payload.get('table') or {}
                ui={'type':'table','table':table} if table.get('columns') else None
                save_chat_message(patient['id'],'user',message,session_id=sid)
                save_chat_message(patient['id'],'assistant',payload['reply'],
                                  message_type='table' if ui else 'text',ui_payload=ui,session_id=sid)
        except Exception:
            logger.warning('Unable to persist patient conversation step')
    return response


@app.route('/chat/patient', methods=['POST'])
@login_required
def chat_patient():
    return appointment_dialog.route(_patient_turn)


def _patient_turn():
    if session.get('role') != 'Patient':
        return jsonify({'success': False, 'message': 'Access denied', 'reply_type': 'text', 'reply': 'Access denied'}), 403
    data = request.get_json(silent=True) or {}
    message = (data.get('message') or data.get('query') or '').strip()

    agent_result = appointment_api.agent_chat(message)
    if agent_result is not None:
        return jsonify(agent_result)
    if not message:
        return jsonify({'success': False, 'message': 'Please enter a message.', 'reply_type': 'text', 'reply': 'Please enter a message.'}), 400

    low = message.lower().strip()
    cancel_terms = {'cancel', 'stop', 'exit', 'back'}
    patient_chat_state = session.get('patient_chat_state')
    pending_doctors = session.get('patient_pending_doctors') or []
    pending_slots = session.get('patient_pending_slots') or []
    selected_doctor = session.get('patient_selected_doctor') or {}
    selected_slot = session.get('patient_selected_slot') or {}
    booking_data = session.get('patient_booking_data') or {}

    def _clear_patient_booking_state():
        session['patient_chat_state'] = None
        session['patient_booking_mode'] = False
        session['patient_pending_doctors'] = []
        session['patient_selected_doctor'] = {}
        session['patient_selected_slot'] = {}
        session['patient_pending_slots'] = []
        session['patient_booking_data'] = {}
        session['patient_pending_departments'] = []
        session['patient_pending_appointments'] = []
        session['patient_selected_appointment'] = {}
        session['patient_pending_reschedule_slots'] = []
        session['patient_selected_reschedule_slot'] = {}

    def _bot_text(msg: str):
        return jsonify({
            'success': True,
            'sender': 'bot',
            'type': 'text',
            'reply_type': 'text',
            'message': msg,
            'reply': msg,
            'response': msg,
            'table': {'columns': [], 'rows': []},
            'columns': [],
            'rows': [],
            'response_id': str(uuid4()),
        })

    def _bot_table(msg: str, columns: list, rows: list):
        return jsonify({
            'success': True,
            'sender': 'bot',
            'type': 'table',
            'reply_type': 'table',
            'message': msg,
            'reply': msg,
            'response': msg,
            'table': {'columns': columns, 'rows': rows},
            'columns': columns,
            'rows': rows,
            'response_id': str(uuid4()),
        })

    def _is_new_intent(msg_lower: str) -> bool:
        checks = [
            'department', 'departments', 'show department', 'list departments', 'available departments',
            'show my appointments', 'view appointment', 'my bookings', 'appointments',
            'view reports', 'show my reports', 'report',
            'medical history', 'history',
            'prescription', 'prescriptions',
            'notification', 'notifications', 'alerts', 'my notifications', 'show notifications',
            'help',
            'book appointment', 'schedule appointment', 'find doctor', 'search doctor',
        ]
        return any(k in msg_lower for k in checks)

    def _intent_priority(msg_lower: str) -> str:
        if msg_lower in cancel_terms:
            return 'CANCEL_FLOW'
        if any(k in msg_lower for k in ['show department', 'list departments', 'available departments']) or msg_lower in {'department', 'departments'}:
            return 'LIST_DEPARTMENTS'
        if any(k in msg_lower for k in ['show my appointments', 'view appointment', 'my bookings', 'upcoming appointments']):
            return 'VIEW_APPOINTMENTS'
        if any(k in msg_lower for k in ['cancel appointment', 'cancel my appointment', 'appointment cancel']):
            return 'CANCEL_APPOINTMENT'
        if any(k in msg_lower for k in ['reschedule appointment', 'reschedule my appointment', 'change appointment', 'change appointment time']) or 'reschedule' in msg_lower:
            return 'RESCHEDULE_APPOINTMENT'
        if any(k in msg_lower for k in ['view reports', 'show my reports', 'lab reports', 'report']):
            return 'VIEW_REPORTS'
        if 'download report' in msg_lower:
            return 'DOWNLOAD_REPORT'
        if any(k in msg_lower for k in ['prescription', 'prescriptions']):
            return 'PRESCRIPTIONS'
        if any(k in msg_lower for k in ['notifications', 'notification', 'alerts', 'my notifications', 'show notifications']):
            return 'NOTIFICATIONS'
        if any(k in msg_lower for k in ['medical history', 'history']):
            return 'MEDICAL_HISTORY'
        if any(k in msg_lower for k in ['find doctor', 'show doctors', 'search doctor', 'doctor available']):
            return 'FIND_DOCTOR'
        if any(k in msg_lower for k in ['book appointment', 'schedule appointment', 'doctor appointment']):
            return 'BOOK_APPOINTMENT'
        if 'help' in msg_lower or msg_lower in {'hi', 'hello', 'hey'}:
            return 'HELP'
        return 'UNKNOWN'

    def _normalize_department(msg: str):
        aliases = {
            'ent': 'ENT',
            'skin': 'Dermatology',
            'dermatology': 'Dermatology',
            'heart': 'Cardiology',
            'cardio': 'Cardiology',
            'cardiology': 'Cardiology',
            'neurologist': 'Neurology',
            'neurology': 'Neurology',
            'ortho': 'Orthopedics',
            'general medicine': 'General Medicine',
        }
        t = (msg or '').lower()
        for k, v in aliases.items():
            if re.search(r'(?<!\w)' + re.escape(k) + r'(?!\w)', t):
                return v
        try:
            conn = get_db_connection()
            rows = conn.execute('SELECT name FROM departments').fetchall()
            conn.close()
            for r in rows:
                n = str(r['name'])
                if re.search(r'(?<!\w)' + re.escape(n.lower()) + r'(?!\w)', t):
                    return n
        except Exception:
            pass
        return None

    def _department_from_symptom(msg: str):
        t = (msg or '').lower()
        symptom_map = [
            (['chest pain', 'heart pain', 'breathing issue', 'breathing problem'], 'Cardiology'),
            (['headache', 'seizure', 'migraine', 'dizziness'], 'Neurology'),
            (['skin allergy', 'rash', 'acne', 'itching'], 'Dermatology'),
            (['ear pain', 'throat pain', 'nose block'], 'ENT'),
            (['fever', 'cough', 'cold', 'body pain'], 'General Medicine'),
            (['bone pain', 'fracture', 'joint pain'], 'Orthopedics'),
            (['stomach pain', 'vomiting', 'digestion problem'], 'Gastroenterology'),
            (['pregnancy', 'period pain'], 'Gynecology'),
            (['child fever', 'baby health'], 'Pediatrics'),
        ]
        for keys, dep in symptom_map:
            if any(k in t for k in keys):
                return dep
        return None

    def _seed_future_slots_for_department(dep_name: str):
        conn = get_db_connection()
        try:
            doctors = conn.execute(
                '''
                SELECT id
                FROM doctors
                WHERE lower(trim(department)) = lower(trim(?))
                  AND lower(coalesce(availability_status,'active')) IN ('active','available')
                ''',
                (dep_name,),
            ).fetchall()
            if not doctors:
                return
            now = datetime.now()
            slot_times = ['10:00', '11:30', '14:00', '16:00']
            created = False
            for d in doctors:
                did = int(d['id'])
                has_future = conn.execute(
                    '''
                    SELECT 1
                    FROM doctor_slots
                    WHERE doctor_id = ?
                      AND lower(coalesce(slot_status,'available')) = 'available'
                      AND NOT EXISTS (SELECT 1 FROM appointments busy WHERE busy.doctor_id=doctor_slots.doctor_id
                         AND busy.appointment_date=doctor_slots.slot_date AND substr(busy.appointment_time,1,5)=substr(doctor_slots.slot_time,1,5)
                         AND lower(busy.status) NOT IN ('cancelled','no-show'))
                      AND slot_date >= ?
                    LIMIT 1
                    ''',
                    (did, now.date().isoformat()),
                ).fetchone()
                if has_future:
                    continue
                for day in range(1, 6):
                    slot_date = (now.date() + timedelta(days=day)).isoformat()
                    for t in slot_times:
                        try:
                            conn.execute(
                                '''
                                INSERT OR IGNORE INTO doctor_slots(doctor_id, slot_date, slot_time, slot_status, created_at, updated_at)
                                VALUES (?, ?, ?, 'Available', ?, ?)
                                ''',
                                (did, slot_date, t, datetime.now().isoformat(sep=' '), datetime.now().isoformat(sep=' ')),
                            )
                            created = True
                        except Exception:
                            continue
            if created:
                conn.commit()
        finally:
            conn.close()

    def _future_slots_for_doctor(doctor_id: int):
        owner = _get_current_patient()
        if not owner:
            return []
        doctor_id = int(doctor_id)
        conn = get_db_connection()
        try:
            rows = conn.execute(
                '''
                SELECT id, slot_date, slot_time
                FROM doctor_slots
                WHERE doctor_id = ?
                  AND slot_date >= date('now', 'localtime')
                  AND lower(coalesce(slot_status,'available')) = 'available'
                      AND NOT EXISTS (SELECT 1 FROM appointments busy WHERE busy.doctor_id=doctor_slots.doctor_id
                         AND busy.appointment_date=doctor_slots.slot_date AND substr(busy.appointment_time,1,5)=substr(doctor_slots.slot_time,1,5)
                         AND lower(busy.status) NOT IN ('cancelled','no-show'))
                  AND datetime(slot_date || ' ' || substr(slot_time, 1, 5)) > datetime('now', 'localtime')
                ORDER BY slot_date, slot_time
                ''',
                (doctor_id,),
            ).fetchall()
            out = []
            now_dt = datetime.now()
            for r in rows:
                d = str(r['slot_date'])
                t = str(r['slot_time'])[:5]
                try:
                    dt = datetime.strptime(f'{d} {t}', '%Y-%m-%d %H:%M')
                    if dt > now_dt and eligible_visit(conn, owner['id'], doctor_id, d, t):
                        out.append({'slot_id': int(r['id']), 'date': d, 'time': t})
                except Exception:
                    continue
            if out:
                return out
        finally:
            conn.close()
        _seed_future_slots_for_doctor(doctor_id)
        conn = get_db_connection()
        try:
            rows = conn.execute(
                '''
                SELECT id, slot_date, slot_time
                FROM doctor_slots
                WHERE doctor_id = ?
                  AND slot_date >= date('now', 'localtime')
                  AND lower(coalesce(slot_status,'available')) = 'available'
                      AND NOT EXISTS (SELECT 1 FROM appointments busy WHERE busy.doctor_id=doctor_slots.doctor_id
                         AND busy.appointment_date=doctor_slots.slot_date AND substr(busy.appointment_time,1,5)=substr(doctor_slots.slot_time,1,5)
                         AND lower(busy.status) NOT IN ('cancelled','no-show'))
                  AND datetime(slot_date || ' ' || substr(slot_time, 1, 5)) > datetime('now', 'localtime')
                ORDER BY slot_date, slot_time
                ''',
                (doctor_id,),
            ).fetchall()
            return [
                {'slot_id': int(r['id']), 'date': str(r['slot_date']), 'time': str(r['slot_time'])[:5]}
                for r in rows if eligible_visit(conn, owner['id'],doctor_id,r['slot_date'],r['slot_time'][:5])
            ]
        finally:
            conn.close()

    def _appointment_status_meta():
        conn = get_db_connection()
        try:
            cols = conn.execute("PRAGMA table_info(appointments)").fetchall()
        finally:
            conn.close()
        names = {str(c['name']).lower() for c in cols}
        status_col = 'status'
        if 'status' in names:
            status_col = 'status'
        elif 'appointment_status' in names:
            status_col = 'appointment_status'
        elif 'booking_status' in names:
            status_col = 'booking_status'
        has_updated_at = 'updated_at' in names
        return status_col, has_updated_at

    def _seed_future_slots_for_doctor(doctor_id: int):
        conn = get_db_connection()
        try:
            now = datetime.now()
            slot_times = ['10:00', '11:30', '14:00', '16:00']
            created = False
            for day in range(1, 6):
                slot_date = (now.date() + timedelta(days=day)).isoformat()
                for t in slot_times:
                    try:
                        conn.execute(
                            '''
                            INSERT OR IGNORE INTO doctor_slots(doctor_id, slot_date, slot_time, slot_status, created_at, updated_at)
                            VALUES (?, ?, ?, 'Available', ?, ?)
                            ''',
                            (int(doctor_id), slot_date, t, datetime.now().isoformat(sep=' '), datetime.now().isoformat(sep=' ')),
                        )
                        created = True
                    except Exception:
                        continue
            if created:
                conn.commit()
        finally:
            conn.close()

    def _upcoming_patient_appointments(patient_id: int):
        status_col, _has_updated_at = _appointment_status_meta()
        conn = get_db_connection()
        try:
            rows = conn.execute(
                f'''
                SELECT id, appointment_id, doctor_id, doctor_name, department, appointment_date, appointment_time, {status_col} AS status
                FROM appointments
                WHERE patient_id = ?
                  AND lower(coalesce({status_col},'')) IN ('booked','pending','confirmed','rescheduled','scheduled','approved')
                  AND appointment_date >= ?
                ORDER BY appointment_date, appointment_time
                ''',
                (patient_id, datetime.now().date().isoformat()),
            ).fetchall()
        finally:
            conn.close()
        out = []
        now_dt = datetime.now()
        for r in rows:
            d_iso = str(r['appointment_date'] or '')
            t_hm = str(r['appointment_time'] or '')[:5]
            try:
                dt_obj = datetime.strptime(f'{d_iso} {t_hm}', '%Y-%m-%d %H:%M')
            except Exception:
                continue
            if dt_obj <= now_dt:
                continue
            out.append({
                'row_id': int(r['id']),
                'appointment_id': str(r['appointment_id'] or r['id']),
                'doctor_id': int(r['doctor_id']),
                'doctor_name': r['doctor_name'],
                'department': r['department'],
                'date': d_iso,
                'time': t_hm,
                'status': r['status'] or 'Pending',
            })
        for i, a in enumerate(out, 1):
            a['row'] = i
        return out

    intent = _intent_priority(low)


    def _is_valid_doctor_selection(msg: str, options: list) -> bool:
        if not options:
            return False
        t = (msg or '').strip()
        if not t:
            return False
        if t.isdigit():
            idx = int(t)
            if 1 <= idx <= len(options):
                return True
        m = re.search(r'(?:doctor|dr)\s*[:#]?\s*(\d+)', t, re.IGNORECASE)
        if m:
            did = int(m.group(1))
            if any(int(o.get('doctor_id', -1)) == did for o in options if str(o.get('doctor_id', '')).isdigit()):
                return True
        low_t = t.lower().replace('.', '').strip()
        for o in options:
            name = str(o.get('doctor_name', '')).lower().replace('.', '').strip()
            if name and (low_t in name or name in low_t):
                return True
        return False

    if intent == 'CANCEL_FLOW':
        _clear_patient_booking_state()
        return _bot_text('Booking cancelled.')

    if intent in {'LIST_DEPARTMENTS', 'VIEW_APPOINTMENTS', 'VIEW_REPORTS', 'MEDICAL_HISTORY', 'PRESCRIPTIONS', 'NOTIFICATIONS', 'HELP', 'BOOK_APPOINTMENT', 'FIND_DOCTOR', 'CANCEL_APPOINTMENT', 'RESCHEDULE_APPOINTMENT'} and patient_chat_state in {'AWAITING_DEPARTMENT_SELECTION', 'AWAITING_DEPARTMENT_OR_SYMPTOM', 'AWAITING_DEPARTMENT', 'AWAITING_DOCTOR_SELECTION', 'AWAITING_SLOT_SELECTION', 'CONFIRM_BOOKING', 'AWAITING_CANCEL_APPOINTMENT_SELECTION', 'CONFIRM_CANCEL_APPOINTMENT', 'AWAITING_RESCHEDULE_APPOINTMENT_SELECTION', 'AWAITING_RESCHEDULE_SLOT_SELECTION', 'CONFIRM_RESCHEDULE_APPOINTMENT'}:
        # start new intent cleanly
        if patient_chat_state == 'AWAITING_DEPARTMENT_SELECTION' and intent in {'FIND_DOCTOR', 'BOOK_APPOINTMENT'}:
            # keep active department selection flow
            pass
        elif intent == 'BOOK_APPOINTMENT':
            # Explicit restart for booking intent to avoid stale confirmation states.
            _clear_patient_booking_state()
        elif intent not in {'BOOK_APPOINTMENT', 'FIND_DOCTOR'}:
            _clear_patient_booking_state()

    if intent == 'NOTIFICATIONS':
        _clear_patient_booking_state()
        patient = _get_current_patient()
        patient_id = (patient['id'] if patient else None) or session.get('patient_id') or session.get('user_id')
        if not patient_id:
            return _bot_text('No notifications found for your account.')
        rows, _unread = get_notifications(int(patient_id))
        if not rows:
            return _bot_text('No notifications found for your account.')
        table_rows = []
        for n in rows:
            created_raw = str(n.get('created_at') or '').strip()
            dt = None
            for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M'):
                try:
                    dt = datetime.strptime(created_raw[:19], fmt)
                    break
                except Exception:
                    continue
            if dt is None:
                try:
                    dt = datetime.fromisoformat(created_raw.replace('Z', ''))
                except Exception:
                    dt = None
            d = dt.strftime('%d/%m/%Y') if dt else '-'
            t = dt.strftime('%I:%M %p') if dt else '-'
            table_rows.append([
                n.get('id'),
                n.get('message') or '',
                n.get('category') or 'General',
                'Read' if int(n.get('is_read') or 0) == 1 else 'Unread',
                d,
                t,
            ])
        return _bot_table(
            'Here are your notifications.',
            ['notification_id', 'message', 'type', 'status', 'date', 'time'],
            table_rows,
        )

    if intent == 'CANCEL_APPOINTMENT':
        _clear_patient_booking_state()
        patient = _get_current_patient()
        if not patient:
            return _bot_text('No appointments found for your account.')
        pending_appts = _upcoming_patient_appointments(int(patient['id']))
        if not pending_appts:
            return _bot_text('No appointments found for your account.')
        session['patient_pending_appointments'] = pending_appts
        session['patient_chat_state'] = 'AWAITING_CANCEL_APPOINTMENT_SELECTION'
        rows = [
            [a['row'], a['appointment_id'], a['doctor_name'], a['department'], datetime.strptime(a['date'], '%Y-%m-%d').strftime('%d/%m/%Y'), datetime.strptime(a['time'], '%H:%M').strftime('%I:%M %p'), a['status']]
            for a in pending_appts
        ]
        return _bot_table(
            'Please select the appointment to cancel by row number or appointment ID.',
            ['row', 'appointment_id', 'doctor_name', 'department', 'date', 'time', 'status'],
            rows,
        )

    if intent == 'RESCHEDULE_APPOINTMENT':
        _clear_patient_booking_state()
        patient = _get_current_patient()
        if not patient:
            return _bot_text('No appointments found for your account.')
        pending_appts = _upcoming_patient_appointments(int(patient['id']))
        if not pending_appts:
            return _bot_text('No appointments found for your account.')
        session['patient_pending_appointments'] = pending_appts
        session['patient_chat_state'] = 'AWAITING_RESCHEDULE_APPOINTMENT_SELECTION'
        rows = [
            [a['row'], a['appointment_id'], a['doctor_name'], a['department'], datetime.strptime(a['date'], '%Y-%m-%d').strftime('%d/%m/%Y'), datetime.strptime(a['time'], '%H:%M').strftime('%I:%M %p'), a['status']]
            for a in pending_appts
        ]
        return _bot_table(
            'Please select the appointment to reschedule by row number or appointment ID.',
            ['row', 'appointment_id', 'doctor_name', 'department', 'date', 'time', 'status'],
            rows,
        )

    if intent == 'LIST_DEPARTMENTS':
        conn = get_db_connection()
        try:
            deps = conn.execute(
                '''
                SELECT d.id AS department_id, d.name AS department_name, COUNT(dr.id) AS available_doctors
                FROM departments d
                LEFT JOIN doctors dr
                  ON lower(trim(dr.department)) = lower(trim(d.name))
                 AND lower(coalesce(dr.availability_status,'active')) IN ('active','available')
                GROUP BY d.id, d.name
                ORDER BY d.name
                '''
            ).fetchall()
        finally:
            conn.close()
        rows = [[r['department_id'], r['department_name'], r['available_doctors']] for r in deps]
        session['patient_pending_departments'] = [
            {'department_id': int(r['department_id']), 'department_name': r['department_name']}
            for r in deps
        ]
        session['patient_chat_state'] = 'AWAITING_DEPARTMENT_SELECTION'
        return _bot_table(
            'Here are the available hospital departments. Please choose by row number, department_id, or department name.',
            ['department_id', 'department_name', 'available_doctors'],
            rows
        )

    if patient_chat_state == 'CONFIRM_BOOKING':
        if low in {'no', 'n'}:
            _clear_patient_booking_state()
            return _bot_text('Booking cancelled. You can search for another doctor or slot.')
        return _bot_text('Confirm booking with yes or no.')

    if patient_chat_state == 'AWAITING_CANCEL_APPOINTMENT_SELECTION':
        if low in cancel_terms:
            _clear_patient_booking_state()
            return _bot_text('Cancellation flow stopped.')
        pending_appts = session.get('patient_pending_appointments') or []
        pick = None
        t = message.strip()
        if t.isdigit():
            v = int(t)
            pick = next((a for a in pending_appts if int(a.get('row', -1)) == v), None) or next((a for a in pending_appts if str(a.get('appointment_id', '')) == str(v)), None)
        if not pick:
            pick = next((a for a in pending_appts if str(a.get('appointment_id', '')).lower() == t.lower()), None)
        if not pick:
            return _bot_text('Please select a valid appointment by row number or appointment ID.')
        session['patient_selected_appointment'] = pick
        session['patient_chat_state'] = 'CONFIRM_CANCEL_APPOINTMENT'
        dd = datetime.strptime(pick['date'], '%Y-%m-%d').strftime('%d/%m/%Y')
        tt = datetime.strptime(pick['time'], '%H:%M').strftime('%I:%M %p')
        return _bot_text(f"Confirm cancellation of appointment {pick['appointment_id']} with {pick['doctor_name']} on {dd} at {tt}? Reply yes or no.")

    if patient_chat_state == 'CONFIRM_CANCEL_APPOINTMENT':
        if low in {'no', 'n'}:
            _clear_patient_booking_state()
            return _bot_text('Cancellation aborted.')
        return _bot_text('Please reply yes or no to confirm cancellation.')

    if patient_chat_state == 'AWAITING_RESCHEDULE_APPOINTMENT_SELECTION':
        if low in cancel_terms:
            _clear_patient_booking_state()
            return _bot_text('Reschedule flow stopped.')
        pending_appts = session.get('patient_pending_appointments') or []
        pick = None
        t = message.strip()
        if t.isdigit():
            v = int(t)
            pick = next((a for a in pending_appts if int(a.get('row', -1)) == v), None) or next((a for a in pending_appts if str(a.get('appointment_id', '')) == str(v)), None)
        if not pick:
            pick = next((a for a in pending_appts if str(a.get('appointment_id', '')).lower() == t.lower()), None)
        if not pick:
            return _bot_text('Please select a valid appointment by row number or appointment ID.')
        patient = _get_current_patient()
        patient_id = int(patient['id']) if patient else None
        if not patient_id:
            _clear_patient_booking_state()
            return _bot_text('No appointments found for your account.')
        conn = get_db_connection()
        try:
            ap = conn.execute(
                '''
                SELECT a.id, a.appointment_id, a.patient_id, a.doctor_id, a.doctor_name, a.appointment_date, a.appointment_time
                FROM appointments a
                WHERE a.patient_id = ?
                  AND (a.appointment_id = ? OR a.id = ?)
                LIMIT 1
                ''',
                (patient_id, str(pick.get('appointment_id') or ''), int(pick.get('row_id') or 0)),
            ).fetchone()
            if not ap:
                _clear_patient_booking_state()
                return _bot_text('Please select a valid appointment by row number or appointment ID.')
            doctor_id = int(ap['doctor_id'])
            doctor_name = ap['doctor_name']
            current_slot = conn.execute(
                '''
                SELECT id
                FROM doctor_slots
                WHERE doctor_id = ?
                  AND slot_date = ?
                  AND slot_time = ?
                LIMIT 1
                ''',
                (doctor_id, str(ap['appointment_date']), str(ap['appointment_time'])[:5]),
            ).fetchone()
            current_slot_id = int(current_slot['id']) if current_slot else None

            def _query_reschedule_slots():
                rows = conn.execute(
                    '''
                    SELECT id, doctor_id, slot_date, slot_time, slot_status
                    FROM doctor_slots
                    WHERE doctor_id = ?
                      AND lower(coalesce(slot_status,'available')) = 'available'
                      AND NOT EXISTS (SELECT 1 FROM appointments busy WHERE busy.doctor_id=doctor_slots.doctor_id
                         AND busy.appointment_date=doctor_slots.slot_date AND substr(busy.appointment_time,1,5)=substr(doctor_slots.slot_time,1,5)
                         AND lower(busy.status) NOT IN ('cancelled','no-show'))
                      AND slot_date >= ?
                      AND (? IS NULL OR id != ?)
                    ORDER BY slot_date, slot_time
                    ''',
                    (doctor_id, datetime.now().date().isoformat(), current_slot_id, current_slot_id),
                ).fetchall()
                out = []
                now_dt = datetime.now()
                for r in rows:
                    d_iso = str(r['slot_date'])
                    t_hm = str(r['slot_time'])[:5]
                    try:
                        dt_obj = datetime.strptime(f'{d_iso} {t_hm}', '%Y-%m-%d %H:%M')
                    except Exception:
                        continue
                    if dt_obj <= now_dt or not eligible_visit(conn, patient_id, doctor_id, d_iso, t_hm, ap['id']):
                        continue
                    out.append({
                        'slot_id': int(r['id']),
                        'doctor_id': int(r['doctor_id']),
                        'doctor_name': doctor_name,
                        'date': d_iso,
                        'time': t_hm,
                        'status': 'Available',
                    })
                return out

            slots = _query_reschedule_slots()
            if not slots:
                print(f"RESCHEDULE SLOT DEBUG: doctor_id={doctor_id}, today={datetime.now().date().isoformat()} no future available slots; seeding test slots")
                conn.close()
                _seed_future_slots_for_doctor(doctor_id)
                conn = get_db_connection()
                slots = _query_reschedule_slots()
        finally:
            try:
                conn.close()
            except Exception:
                pass
        if not slots:
            _clear_patient_booking_state()
            return _bot_text('Doctors are available, but no future slots are currently open. Please try another date.')
        pick['doctor_id'] = int(slots[0]['doctor_id'])
        pick['doctor_name'] = slots[0]['doctor_name']
        session['patient_selected_appointment'] = pick
        session['patient_pending_reschedule_slots'] = [{'row': i, **s} for i, s in enumerate(slots, 1)]
        session['patient_chat_state'] = 'AWAITING_RESCHEDULE_SLOT_SELECTION'
        rows = [[i, s['slot_id'], s['doctor_name'], datetime.strptime(s['date'], '%Y-%m-%d').strftime('%d/%m/%Y'), datetime.strptime(str(s['time'])[:5], '%H:%M').strftime('%I:%M %p'), s['status']] for i, s in enumerate(slots, 1)]
        return _bot_table(
            'Please select a new slot by row number or slot ID.',
            ['row', 'slot_id', 'doctor_name', 'available_date', 'available_time', 'status'],
            rows,
        )

    if patient_chat_state == 'AWAITING_RESCHEDULE_SLOT_SELECTION':
        if low in cancel_terms:
            _clear_patient_booking_state()
            return _bot_text('Reschedule flow stopped.')
        slots = session.get('patient_pending_reschedule_slots') or []
        chosen = None
        t = message.strip()
        if t.isdigit():
            v = int(t)
            chosen = next((s for s in slots if int(s.get('row', -1)) == v), None) or next((s for s in slots if int(s.get('slot_id', -1)) == v), None)
        if not chosen:
            return _bot_text('Please select a valid slot by row number or slot ID.')
        session['patient_selected_reschedule_slot'] = chosen
        session['patient_chat_state'] = 'CONFIRM_RESCHEDULE_APPOINTMENT'
        dd = datetime.strptime(chosen['date'], '%Y-%m-%d').strftime('%d/%m/%Y')
        tt = datetime.strptime(str(chosen['time'])[:5], '%H:%M').strftime('%I:%M %p')
        return _bot_text(f"Confirm reschedule to {dd} at {tt}? Reply yes or no.")

    if patient_chat_state == 'CONFIRM_RESCHEDULE_APPOINTMENT':
        if low in {'no', 'n'}:
            _clear_patient_booking_state()
            return _bot_text('Reschedule cancelled.')
        return _bot_text('Please reply yes or no to confirm reschedule.')

    if patient_chat_state in {'AWAITING_DEPARTMENT', 'AWAITING_DEPARTMENT_OR_SYMPTOM'}:
        if low in cancel_terms:
            _clear_patient_booking_state()
            return _bot_text('Booking cancelled.')
        generic_terms = {
            'department', 'departments', 'doctor', 'doctors', 'find doctor',
            'search doctor', 'search', 'symptom', 'symptoms', 'appointment'
        }
        if low in generic_terms:
            return _bot_text('Please enter a valid department name like ENT, Neurology, Cardiology, Dermatology, or describe your symptom.')
        dep_from_state = _normalize_department(message) or _department_from_symptom(message)
        if not dep_from_state:
            return _bot_text('Please enter a valid department name like ENT, Neurology, Cardiology, Dermatology, or describe your symptom.')
        conn = get_db_connection()
        try:
            docs = conn.execute(
                '''
                SELECT id, full_name, department, specialization, availability_status
                FROM doctors
                WHERE lower(trim(department)) = lower(trim(?))
                  AND lower(coalesce(availability_status,'active')) IN ('active','available')
                ORDER BY full_name
                ''',
                (dep_from_state,),
            ).fetchall()
        finally:
            conn.close()
        if not docs:
            return _bot_text('No doctors are currently available for this department. Please try another department or date.')
        doctor_rows = []
        pending = []
        for i, d in enumerate(docs, 1):
            availability = d['availability_status'] or 'Active'
            doctor_rows.append([i, d['id'], d['full_name'], d['department'], d['specialization'] or '-', availability])
            pending.append({
                'doctor_id': int(d['id']),
                'doctor_name': d['full_name'],
                'department': d['department'],
                'specialization': d['specialization'] or '-',
            })
        session['patient_pending_doctors'] = pending
        session['patient_chat_state'] = 'AWAITING_DOCTOR_SELECTION'
        hint = _department_from_symptom(message)
        msg = f'Based on your symptoms, I suggest {dep_from_state}. Please choose a doctor.' if hint else 'Please choose a doctor by doctor_id, doctor name, or row number.'
        return _bot_table(
            msg,
            ['row', 'doctor_id', 'doctor_name', 'department', 'specialization', 'availability'],
            doctor_rows,
        )

    if patient_chat_state == 'AWAITING_DEPARTMENT_SELECTION':
        if low in cancel_terms:
            _clear_patient_booking_state()
            return _bot_text('Booking cancelled.')

        pending_departments = session.get('patient_pending_departments') or []
        selected_department = None
        t = message.strip()
        if t.isdigit():
            v = int(t)
            if 1 <= v <= len(pending_departments):
                selected_department = pending_departments[v - 1]['department_name']
            if not selected_department:
                by_id = next((d for d in pending_departments if int(d.get('department_id', -1)) == v), None)
                if by_id:
                    selected_department = by_id['department_name']
        if not selected_department:
            low_t = t.lower()
            by_name = next((d for d in pending_departments if str(d.get('department_name', '')).lower() == low_t), None)
            if by_name:
                selected_department = by_name['department_name']
        if not selected_department:
            selected_department = _normalize_department(message) or _department_from_symptom(message)
        if not selected_department:
            return _bot_text('Please enter a valid department name like ENT, Neurology, Cardiology, Dermatology, or describe your symptom.')

        conn = get_db_connection()
        try:
            rows = conn.execute(
                '''
                SELECT d.id AS doctor_id, d.full_name AS doctor_name, d.department, d.specialization,
                       s.id AS slot_id, s.slot_date, s.slot_time
                FROM doctors d
                JOIN doctor_slots s ON s.doctor_id = d.id
                WHERE lower(trim(d.department)) = lower(trim(?))
                  AND lower(coalesce(d.availability_status,'active')) IN ('active','available')
                  AND lower(coalesce(s.slot_status,'available')) = 'available'
                      AND NOT EXISTS (SELECT 1 FROM appointments busy WHERE busy.doctor_id=s.doctor_id
                         AND busy.appointment_date=s.slot_date AND substr(busy.appointment_time,1,5)=substr(s.slot_time,1,5)
                         AND lower(busy.status) NOT IN ('cancelled','no-show'))
                ORDER BY s.slot_date, s.slot_time, d.full_name
                ''',
                (selected_department,),
            ).fetchall()
        finally:
            conn.close()

        now_dt = datetime.now()
        table_rows = []
        pending_slots = []
        pending_doctors_map = {}
        row_idx = 1
        for r in rows:
            d_iso = str(r['slot_date'])
            t_hm = str(r['slot_time'])[:5]
            try:
                dt_obj = datetime.strptime(f'{d_iso} {t_hm}', '%Y-%m-%d %H:%M')
            except Exception:
                continue
            if dt_obj <= now_dt:
                continue
            dd = dt_obj.strftime('%d/%m/%Y')
            tt = dt_obj.strftime('%I:%M %p')
            table_rows.append([
                row_idx,
                int(r['doctor_id']),
                r['doctor_name'],
                r['department'],
                r['specialization'] or '-',
                dd,
                tt,
                int(r['slot_id']),
            ])
            pending_slots.append({
                'row': row_idx,
                'slot_id': int(r['slot_id']),
                'doctor_id': int(r['doctor_id']),
                'doctor_name': r['doctor_name'],
                'date': d_iso,
                'time': t_hm,
                'department': r['department'],
                'specialization': r['specialization'] or '-',
            })
            if int(r['doctor_id']) not in pending_doctors_map:
                pending_doctors_map[int(r['doctor_id'])] = {
                    'doctor_id': int(r['doctor_id']),
                    'doctor_name': r['doctor_name'],
                    'department': r['department'],
                    'specialization': r['specialization'] or '-',
                }
            row_idx += 1

        if not table_rows:
            _seed_future_slots_for_department(selected_department)
            conn = get_db_connection()
            try:
                rows = conn.execute(
                    '''
                    SELECT d.id AS doctor_id, d.full_name AS doctor_name, d.department, d.specialization,
                           s.id AS slot_id, s.slot_date, s.slot_time
                    FROM doctors d
                    JOIN doctor_slots s ON s.doctor_id = d.id
                    WHERE lower(trim(d.department)) = lower(trim(?))
                      AND lower(coalesce(d.availability_status,'active')) IN ('active','available')
                      AND lower(coalesce(s.slot_status,'available')) = 'available'
                      AND NOT EXISTS (SELECT 1 FROM appointments busy WHERE busy.doctor_id=s.doctor_id
                         AND busy.appointment_date=s.slot_date AND substr(busy.appointment_time,1,5)=substr(s.slot_time,1,5)
                         AND lower(busy.status) NOT IN ('cancelled','no-show'))
                    ORDER BY s.slot_date, s.slot_time, d.full_name
                    ''',
                    (selected_department,),
                ).fetchall()
            finally:
                conn.close()
            now_dt = datetime.now()
            table_rows = []
            pending_slots = []
            pending_doctors_map = {}
            row_idx = 1
            for r in rows:
                d_iso = str(r['slot_date']); t_hm = str(r['slot_time'])[:5]
                try:
                    dt_obj = datetime.strptime(f'{d_iso} {t_hm}', '%Y-%m-%d %H:%M')
                except Exception:
                    continue
                if dt_obj <= now_dt:
                    continue
                dd = dt_obj.strftime('%d/%m/%Y'); tt = dt_obj.strftime('%I:%M %p')
                table_rows.append([row_idx, int(r['doctor_id']), r['doctor_name'], r['department'], r['specialization'] or '-', dd, tt, int(r['slot_id'])])
                pending_slots.append({'row': row_idx, 'slot_id': int(r['slot_id']), 'doctor_id': int(r['doctor_id']), 'doctor_name': r['doctor_name'], 'date': d_iso, 'time': t_hm, 'department': r['department'], 'specialization': r['specialization'] or '-'})
                if int(r['doctor_id']) not in pending_doctors_map:
                    pending_doctors_map[int(r['doctor_id'])] = {'doctor_id': int(r['doctor_id']), 'doctor_name': r['doctor_name'], 'department': r['department'], 'specialization': r['specialization'] or '-'}
                row_idx += 1
        if not table_rows:
                return _bot_text('Doctors are available, but no future slots are currently open. Please try another date.')

        session['patient_pending_doctors'] = list(pending_doctors_map.values())
        session['patient_pending_slots'] = pending_slots
        session['patient_chat_state'] = 'AWAITING_DOCTOR_SELECTION'
        return _bot_table(
            'Please choose a doctor by doctor_id, doctor name, or row number.',
            ['row', 'doctor_id', 'doctor_name', 'department', 'specialization', 'available_date', 'available_time', 'slot_id'],
            table_rows,
        )

    if patient_chat_state == 'AWAITING_SLOT_SELECTION':
        if intent not in {'UNKNOWN', 'BOOK_APPOINTMENT', 'FIND_DOCTOR'}:
            _clear_patient_booking_state()
        else:
            chosen = None
            if message.strip().isdigit():
                idx = int(message.strip()) - 1
                if 0 <= idx < len(pending_slots):
                    chosen = pending_slots[idx]
            if not chosen:
                m = re.search(r'slot(?:_id)?\s*[:#]?\s*(\d+)', message, re.IGNORECASE)
                if m:
                    sid = int(m.group(1))
                    chosen = next((s for s in pending_slots if int(s.get('slot_id', -1)) == sid), None)
            if not chosen:
                d = re.search(r'\b([0-3]?\d/[01]?\d/20\d{2}|20\d{2}-\d{2}-\d{2})\b', message)
                tm = re.search(r'\b([01]?\d|2[0-3]):([0-5]\d)\b|\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(am|pm)\b', message, re.IGNORECASE)
                if d and tm:
                    dval = d.group(1)
                    if '/' in dval:
                        parts = dval.split('/')
                        dval = f"{parts[2]}-{int(parts[1]):02d}-{int(parts[0]):02d}"
                    tval = None
                    if tm.group(1) is not None:
                        tval = f"{int(tm.group(1)):02d}:{tm.group(2)}"
                    else:
                        hh = int(tm.group(3)); mm = int(tm.group(4) or 0); mer = tm.group(5).lower()
                        if mer == 'pm' and hh != 12: hh += 12
                        if mer == 'am' and hh == 12: hh = 0
                        tval = f"{hh:02d}:{mm:02d}"
                    chosen = next((s for s in pending_slots if s.get('date') == dval and str(s.get('time'))[:5] == tval), None)
            if not chosen:
                return _bot_text('Please select a valid slot using row number, slot ID, or date and time. Type cancel to stop booking.')
            booking_data = {
                'doctor_id': int(selected_doctor.get('doctor_id')),
                'doctor_name': selected_doctor.get('doctor_name'),
                'slot_id': int(chosen.get('slot_id')),
                'date': chosen.get('date'),
                'time': str(chosen.get('time'))[:5],
                'reason': message,
            }
            session['patient_selected_slot'] = {
                'slot_id': int(chosen.get('slot_id')),
                'date': chosen.get('date'),
                'time': str(chosen.get('time'))[:5],
            }
            session['patient_booking_data'] = booking_data
            session['patient_chat_state'] = 'CONFIRM_BOOKING'
            dd = datetime.strptime(booking_data['date'], '%Y-%m-%d').strftime('%d/%m/%Y')
            t12 = datetime.strptime(booking_data['time'], '%H:%M').strftime('%I:%M %p')
            return _bot_text(f"Confirm booking with {booking_data['doctor_name']} on {dd} at {t12}? Reply yes or no.")

    if patient_chat_state == 'AWAITING_DOCTOR_SELECTION':
        if low in cancel_terms:
            _clear_patient_booking_state()
            return _bot_text('Booking cancelled.')
        if _is_new_intent(low):
            _clear_patient_booking_state()
        elif not _is_valid_doctor_selection(message, pending_doctors):
            warn_msg = 'Please select a valid doctor using row number, doctor ID, or doctor name. Type cancel to stop booking.'
            return _bot_text(warn_msg)
        else:
            # If slot rows are already shown (department selection flow), allow direct row/slot pick.
            if pending_slots:
                chosen_slot = None
                t = message.strip()
                if t.isdigit():
                    v = int(t)
                    chosen_slot = next((s for s in pending_slots if int(s.get('row', -1)) == v), None)
                    if not chosen_slot:
                        chosen_slot = next((s for s in pending_slots if int(s.get('slot_id', -1)) == v), None)
                    if not chosen_slot:
                        chosen_slot = next((s for s in pending_slots if int(s.get('doctor_id', -1)) == v), None)
                if not chosen_slot:
                    m = re.search(r'slot(?:_id)?\s*[:#]?\s*(\d+)', t, re.IGNORECASE)
                    if m:
                        sid = int(m.group(1))
                        chosen_slot = next((s for s in pending_slots if int(s.get('slot_id', -1)) == sid), None)
                if not chosen_slot:
                    mdoc = re.search(r'(?:doctor|dr)\s*[:#]?\s*(\d+)', t, re.IGNORECASE)
                    if mdoc:
                        did = int(mdoc.group(1))
                        chosen_slot = next((s for s in pending_slots if int(s.get('doctor_id', -1)) == did), None)
                if not chosen_slot:
                    low_t = t.lower().replace('.', '').strip()
                    chosen_slot = next(
                        (s for s in pending_slots if str(s.get('doctor_name', '')).lower().replace('.', '').strip() == low_t),
                        None,
                    ) or next(
                        (s for s in pending_slots if low_t and low_t in str(s.get('doctor_name', '')).lower().replace('.', '').strip()),
                        None,
                    )
                if not chosen_slot:
                    return _bot_text('Please select a valid doctor using row number, doctor ID, or doctor name. Type cancel to stop booking.')
                session['patient_selected_doctor'] = {
                    'doctor_id': int(chosen_slot['doctor_id']),
                    'doctor_name': chosen_slot['doctor_name'],
                    'department': chosen_slot['department'],
                    'specialization': chosen_slot['specialization'],
                }
                session['patient_selected_slot'] = {
                    'slot_id': int(chosen_slot['slot_id']),
                    'date': chosen_slot['date'],
                    'time': str(chosen_slot['time'])[:5],
                }
                session['patient_booking_data'] = {
                    'doctor_id': int(chosen_slot['doctor_id']),
                    'doctor_name': chosen_slot['doctor_name'],
                    'slot_id': int(chosen_slot['slot_id']),
                    'date': chosen_slot['date'],
                    'time': str(chosen_slot['time'])[:5],
                    'reason': message,
                }
                session['patient_chat_state'] = 'CONFIRM_BOOKING'
                dd = datetime.strptime(chosen_slot['date'], '%Y-%m-%d').strftime('%d/%m/%Y')
                tt = datetime.strptime(str(chosen_slot['time'])[:5], '%H:%M').strftime('%I:%M %p')
                return _bot_text(f"Confirm booking with {chosen_slot['doctor_name']} on {dd} at {tt}? Reply yes or no.")

            chosen_doctor = None
            t = message.strip()
            if t.isdigit():
                idx = int(t) - 1
                if 0 <= idx < len(pending_doctors):
                    chosen_doctor = pending_doctors[idx]
            if not chosen_doctor:
                m = re.search(r'(?:doctor|dr)\s*[:#]?\s*(\d+)', t, re.IGNORECASE)
                if m:
                    did = int(m.group(1))
                    chosen_doctor = next((o for o in pending_doctors if str(o.get('doctor_id', '')).isdigit() and int(o.get('doctor_id')) == did), None)
            if not chosen_doctor:
                low_t = t.lower().replace('.', '').strip()
                for o in pending_doctors:
                    nm = str(o.get('doctor_name', '')).lower().replace('.', '').strip()
                    if nm and (low_t in nm or nm in low_t):
                        chosen_doctor = o
                        break
            if not chosen_doctor:
                return _bot_text('Please select a valid doctor using row number, doctor ID, or doctor name. Type cancel to stop booking.')
            slots = _future_slots_for_doctor(int(chosen_doctor['doctor_id']))
            if not slots:
                return _bot_text('No future slots are available for this doctor.')
            session['patient_selected_doctor'] = chosen_doctor
            session['patient_pending_slots'] = slots
            session['patient_chat_state'] = 'AWAITING_SLOT_SELECTION'
            rows = []
            slot_lines = []
            for i, s in enumerate(slots, 1):
                dd = datetime.strptime(s['date'], '%Y-%m-%d').strftime('%d/%m/%Y')
                tt = datetime.strptime(str(s['time'])[:5], '%H:%M').strftime('%I:%M %p')
                rows.append([i, s['slot_id'], chosen_doctor.get('doctor_name'), dd, tt, 'Available'])
                slot_lines.append(f"{i}. {datetime.strptime(s['date'], '%Y-%m-%d').strftime('%d/%m/%Y')} - {tt}")
            return _bot_table(
                f"Available slots for {chosen_doctor.get('doctor_name')}:\n\n" + "\n".join(slot_lines) + "\n\nPlease select your preferred slot number.",
                ['row', 'slot_id', 'doctor_name', 'date', 'time', 'status'],
                rows,
            )

    if intent in {'FIND_DOCTOR', 'BOOK_APPOINTMENT'}:
        if intent == 'BOOK_APPOINTMENT' and low in {'book appointment', 'appointment', 'schedule appointment', 'doctor appointment'}:
            _clear_patient_booking_state()
            session['patient_chat_state'] = 'AWAITING_DEPARTMENT_OR_SYMPTOM'
            session['patient_booking_mode'] = True
            return _bot_text('Please tell me the department or symptom to find a suitable doctor.')
        dep = _normalize_department(message)
        if not dep:
            if intent == 'BOOK_APPOINTMENT':
                _clear_patient_booking_state()
                session['patient_chat_state'] = 'AWAITING_DEPARTMENT_OR_SYMPTOM'
                session['patient_booking_mode'] = True
                return _bot_text('Please tell me the department or symptom to find a suitable doctor.')
            session['patient_chat_state'] = 'AWAITING_DEPARTMENT_OR_SYMPTOM'
            return _bot_text('Please tell me the department or symptom to find a suitable doctor.')
        conn = get_db_connection()
        try:
            rows = conn.execute(
                '''
                SELECT d.id AS doctor_id, d.full_name AS doctor_name, d.department, d.specialization,
                       s.id AS slot_id, s.slot_date, s.slot_time
                FROM doctors d
                JOIN doctor_slots s ON s.doctor_id = d.id
                WHERE lower(trim(d.department)) = lower(trim(?))
                  AND lower(coalesce(d.availability_status,'active')) IN ('active','available')
                  AND lower(coalesce(s.slot_status,'available')) = 'available'
                      AND NOT EXISTS (SELECT 1 FROM appointments busy WHERE busy.doctor_id=s.doctor_id
                         AND busy.appointment_date=s.slot_date AND substr(busy.appointment_time,1,5)=substr(s.slot_time,1,5)
                         AND lower(busy.status) NOT IN ('cancelled','no-show'))
                ORDER BY s.slot_date, s.slot_time, d.full_name
                ''',
                (dep,),
            ).fetchall()
        finally:
            conn.close()
        now_dt = datetime.now()
        doctor_rows = []
        pending_slots = []
        pending_doctors_map = {}
        row_idx = 1
        for r in rows:
            d_iso = str(r['slot_date'])
            t_hm = str(r['slot_time'])[:5]
            try:
                dt_obj = datetime.strptime(f'{d_iso} {t_hm}', '%Y-%m-%d %H:%M')
            except Exception:
                continue
            if dt_obj <= now_dt:
                continue
            dd = dt_obj.strftime('%d/%m/%Y')
            tt = dt_obj.strftime('%I:%M %p')
            doctor_rows.append([
                row_idx,
                int(r['doctor_id']),
                r['doctor_name'],
                r['department'],
                r['specialization'] or '-',
                dd,
                tt,
                int(r['slot_id']),
                'Available',
            ])
            pending_slots.append({
                'row': row_idx,
                'slot_id': int(r['slot_id']),
                'doctor_id': int(r['doctor_id']),
                'doctor_name': r['doctor_name'],
                'date': d_iso,
                'time': t_hm,
                'department': r['department'],
                'specialization': r['specialization'] or '-',
            })
            if int(r['doctor_id']) not in pending_doctors_map:
                pending_doctors_map[int(r['doctor_id'])] = {
                    'doctor_id': int(r['doctor_id']),
                    'doctor_name': r['doctor_name'],
                    'department': r['department'],
                    'specialization': r['specialization'] or '-',
                }
            row_idx += 1
        if not doctor_rows:
            _seed_future_slots_for_department(dep)
            conn = get_db_connection()
            try:
                rows = conn.execute(
                    '''
                    SELECT d.id AS doctor_id, d.full_name AS doctor_name, d.department, d.specialization,
                           s.id AS slot_id, s.slot_date, s.slot_time
                    FROM doctors d
                    JOIN doctor_slots s ON s.doctor_id = d.id
                    WHERE lower(trim(d.department)) = lower(trim(?))
                      AND lower(coalesce(d.availability_status,'active')) IN ('active','available')
                      AND lower(coalesce(s.slot_status,'available')) = 'available'
                      AND NOT EXISTS (SELECT 1 FROM appointments busy WHERE busy.doctor_id=s.doctor_id
                         AND busy.appointment_date=s.slot_date AND substr(busy.appointment_time,1,5)=substr(s.slot_time,1,5)
                         AND lower(busy.status) NOT IN ('cancelled','no-show'))
                    ORDER BY s.slot_date, s.slot_time, d.full_name
                    ''',
                    (dep,),
                ).fetchall()
            finally:
                conn.close()
            now_dt = datetime.now()
            doctor_rows = []
            pending_slots = []
            pending_doctors_map = {}
            row_idx = 1
            for r in rows:
                d_iso = str(r['slot_date']); t_hm = str(r['slot_time'])[:5]
                try:
                    dt_obj = datetime.strptime(f'{d_iso} {t_hm}', '%Y-%m-%d %H:%M')
                except Exception:
                    continue
                if dt_obj <= now_dt:
                    continue
                dd = dt_obj.strftime('%d/%m/%Y'); tt = dt_obj.strftime('%I:%M %p')
                doctor_rows.append([row_idx, int(r['doctor_id']), r['doctor_name'], r['department'], r['specialization'] or '-', dd, tt, int(r['slot_id']), 'Available'])
                pending_slots.append({'row': row_idx, 'slot_id': int(r['slot_id']), 'doctor_id': int(r['doctor_id']), 'doctor_name': r['doctor_name'], 'date': d_iso, 'time': t_hm, 'department': r['department'], 'specialization': r['specialization'] or '-'})
                if int(r['doctor_id']) not in pending_doctors_map:
                    pending_doctors_map[int(r['doctor_id'])] = {'doctor_id': int(r['doctor_id']), 'doctor_name': r['doctor_name'], 'department': r['department'], 'specialization': r['specialization'] or '-'}
                row_idx += 1
        if not doctor_rows:
            return _bot_text('No doctors are currently available for this department.')
        session['patient_pending_doctors'] = list(pending_doctors_map.values())
        session['patient_pending_slots'] = pending_slots
        session['patient_chat_state'] = 'AWAITING_DOCTOR_SELECTION'
        session['patient_selected_doctor'] = {}
        session['patient_booking_data'] = {}
        return _bot_table(
            'Please choose a doctor by doctor_id, doctor name, or row number.',
            ['row', 'doctor_id', 'doctor_name', 'department', 'specialization', 'available_date', 'available_time', 'slot_id', 'status'],
            doctor_rows,
        )

    g.patient_history_managed = True
    result = process_patient_chatbot_message(session.get('user_id'), message)
    result_state = (result or {}).get('state') or {}
    awaiting = str(result_state.get('awaiting') or '').lower()
    if awaiting == 'doctor_selection':
        session['patient_chat_state'] = 'AWAITING_DOCTOR_SELECTION'
        session['patient_pending_doctors'] = result_state.get('doctor_options') or []
    else:
        if intent in {'VIEW_APPOINTMENTS', 'VIEW_REPORTS', 'MEDICAL_HISTORY', 'PRESCRIPTIONS', 'NOTIFICATIONS', 'CANCEL_APPOINTMENT', 'RESCHEDULE_APPOINTMENT', 'HELP'}:
            _clear_patient_booking_state()
    patient = _get_current_patient()
    if patient:
        session_id = _ensure_chat_session_id()
        save_chat_message(
            patient['id'],
            'user',
            message,
            message_type='text',
            ui_payload=None,
            session_id=session_id,
        )
        assistant_message = result.get('response', '') or ''
        assistant_type = (result.get('ui') or {}).get('type', 'text')
        assistant_ui = result.get('ui')
        should_save_assistant = True
        try:
            conn = get_db_connection()
            last_assistant = conn.execute(
                '''
                SELECT message, message_type, metadata_json
                FROM chat_history
                WHERE patient_id = ? AND role = 'assistant' AND session_id = ?
                ORDER BY id DESC
                LIMIT 1
                ''',
                (patient['id'], session_id),
            ).fetchone()
            conn.close()
            if last_assistant:
                last_msg = str(last_assistant['message'] or '')
                last_type = str(last_assistant['message_type'] or 'text')
                last_meta = str(last_assistant['metadata_json'] or '')
                cur_meta = json.dumps(assistant_ui, sort_keys=True) if assistant_ui is not None else ''
                if last_msg == assistant_message and last_type == str(assistant_type or 'text') and last_meta == cur_meta:
                    should_save_assistant = False
        except Exception:
            should_save_assistant = True
        if should_save_assistant:
            save_chat_message(
                patient['id'],
                'assistant',
                assistant_message,
                message_type=assistant_type,
                ui_payload=assistant_ui,
                session_id=session_id,
            )
    return jsonify(result)


@app.route('/chat/doctor', methods=['POST'])
@login_required
def chat_doctor():
    return _chat_role_handler('doctor')


@app.route('/chat/admin', methods=['POST'])
@login_required
def chat_admin():
    return _chat_role_handler('admin')


@app.route('/chat/lab', methods=['POST'])
@login_required
def chat_lab():
    return _chat_role_handler('lab')


@app.route('/chat/patient-flow', methods=['POST'])
@login_required
def chat_patient_flow():
    return _chat_role_handler('patient_flow')


@app.route('/chat/diagnostic', methods=['POST'])
@login_required
def chat_diagnostic():
    return _chat_role_handler('diagnostic')


@app.route('/api/role-chat-history', methods=['GET'])
@login_required
def role_chat_history_api():
    role = session.get('role')
    if role == 'Patient':
        return jsonify({'success': False, 'message': 'Use patient chat history endpoint.'}), 400
    limit = request.args.get('limit', default=120, type=int)
    rows = get_role_chat_history(session.get('user_id'), role, limit=limit)
    return jsonify({'success': True, 'history': rows})

if __name__ == '__main__':
    import socket
    from werkzeug.serving import ThreadedWSGIServer

    class HospitalServer(ThreadedWSGIServer):
        # On Windows SO_REUSEADDR can allow two independent Flask versions
        # to accept requests on the same endpoint. Bind before migrating.
        allow_reuse_address = os.name != 'nt'

        def server_bind(self):
            if os.name == 'nt':
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

    with HospitalServer('127.0.0.1',5000,app) as server:
        prepare_appointments()
        server.log_startup()
        monitor = appointment_ops.start() if os.getenv('HSAS_SCHEDULER','1')=='1' else None
        try:
            server.serve_forever()
        finally:
            if monitor:
                monitor.set()
