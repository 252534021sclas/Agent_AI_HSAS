from datetime import datetime
from uuid import uuid4
from agents.appointment_policy import eligible, now, notify, stamp
from agents.appointment_ops import times

from database.db_setup import get_db_connection


def _get_patient_by_user(conn, user_id):
    return conn.execute('SELECT * FROM patients WHERE user_id = ?', (user_id,)).fetchone()


def _get_doctor_by_user(conn, user_id):
    return conn.execute('SELECT * FROM doctors WHERE user_id = ?', (user_id,)).fetchone()


def _is_past_slot(date_text, time_text):
    slot_dt = datetime.fromisoformat(f'{date_text} {time_text}')
    return slot_dt <= now()


def _validate_appointment_datetime(appointment_date, appointment_time):
    if appointment_date and 'T' in str(appointment_date):
        appointment_date = str(appointment_date).split('T')[0]
    appointment_time = str(appointment_time).strip()[:5] if appointment_time else appointment_time
    try:
        date_obj = datetime.strptime(appointment_date, '%Y-%m-%d').date()
        time_obj = datetime.strptime(appointment_time, '%H:%M').time()
    except ValueError:
        return False, 'Invalid date/time format. Use YYYY-MM-DD and HH:MM.'

    if date_obj < now().date():
        return False, 'Appointment date cannot be in the past.'
    if date_obj == now().date() and datetime.combine(date_obj, time_obj) <= now():
        return False, 'Please choose a future time slot.'
    return True, ''


def get_all_appointments(role=None, user_id=None):
    conn = get_db_connection()
    params = []
    where = ''

    if role == 'Patient':
        patient = _get_patient_by_user(conn, user_id)
        where = 'WHERE a.patient_id = ?' if patient else 'WHERE 1 = 0'
        if patient:
            params.append(patient['id'])
    elif role == 'Doctor':
        doctor = _get_doctor_by_user(conn, user_id)
        where = 'WHERE a.doctor_id = ?' if doctor else 'WHERE 1 = 0'
        if doctor:
            params.append(doctor['id'])

    rows = conn.execute(
        f'''
        SELECT
            a.id,
            a.appointment_id,
            p.patient_id AS patient_id,
            a.doctor_id,
            a.patient_name,
            a.doctor_name,
            a.department,
            a.appointment_date,
            a.appointment_time,
            (SELECT estimate FROM appointment_tracking WHERE visit=a.id) AS estimate,
            a.status,
            a.visit_type,
            a.booking_source,
            a.reason_for_visit,
            a.ai_insight
        FROM appointments a
        JOIN patients p ON p.id = a.patient_id
        {where}
        ORDER BY a.appointment_date DESC, a.appointment_time DESC
        ''',
        params,
    ).fetchall()
    conn.close()
    return rows


def get_appointment_stats(role=None, user_id=None):
    conn = get_db_connection()
    today = now().date().isoformat()

    if role == 'Patient':
        patient = _get_patient_by_user(conn, user_id)
        if not patient:
            conn.close()
            return {'today_appointments': 0, 'pending_confirmation': 0, 'doctors_available': 0, 'cancellations': 0}
        filter_sql = 'patient_id = ?'
        filter_params = (patient['id'],)
    elif role == 'Doctor':
        doctor = _get_doctor_by_user(conn, user_id)
        if not doctor:
            conn.close()
            return {'today_appointments': 0, 'pending_confirmation': 0, 'doctors_available': 0, 'cancellations': 0}
        filter_sql = 'doctor_id = ?'
        filter_params = (doctor['id'],)
    else:
        filter_sql = '1 = 1'
        filter_params = ()

    today_count = conn.execute(f'SELECT COUNT(*) FROM appointments WHERE appointment_date = ? AND {filter_sql}', (today, *filter_params)).fetchone()[0]
    pending_count = conn.execute(f'SELECT COUNT(*) FROM appointments WHERE status IN ("Booked", "Rescheduled") AND {filter_sql}', filter_params).fetchone()[0]
    cancelled_count = conn.execute(f'SELECT COUNT(*) FROM appointments WHERE status = "Cancelled" AND {filter_sql}', filter_params).fetchone()[0]
    available_doctors = conn.execute('SELECT COUNT(*) FROM doctors WHERE availability_status = "Available"').fetchone()[0]
    conn.close()
    return {
        'today_appointments': today_count,
        'pending_confirmation': pending_count,
        'doctors_available': available_doctors,
        'cancellations': cancelled_count,
    }


def find_available_slots(doctor_id, date, patient_id=None):
    conn = get_db_connection()
    try:
        day = datetime.strptime(date, '%Y-%m-%d').date()
        doc = conn.execute('SELECT * FROM doctors WHERE id=?',(doctor_id,)).fetchone()
        if not doc or day < now().date():
            return []
        return [t for t in times(conn,doc,date) if eligible(conn,patient_id,doc['id'],date,t)]
    except (TypeError,ValueError):
        return []
    finally:
        conn.close()


def _conflict(conn, pid, did):
    conn.execute("""INSERT INTO appointment_decisions
        (created,patient_id,doctor_id,scenario,action,reason,rules,status,notified)
        VALUES(?,?,?,'manual','Conflict','Slot unavailable. Existing reservation preserved',
        'Time, shift, capacity and overlap checks','declined',0)""",(stamp(now()),pid,did))
    conn.commit()


def create_appointment(patient_id, doctor_id, appointment_date, appointment_time, patient_name=None, user_id=None):
    if appointment_date and 'T' in str(appointment_date):
        appointment_date = str(appointment_date).split('T')[0]
    appointment_time = str(appointment_time).strip()[:5]
    is_valid, message = _validate_appointment_datetime(appointment_date, appointment_time)
    if not is_valid:
        return {'success': False, 'message': message}

    conn = get_db_connection()
    conn.execute('BEGIN IMMEDIATE')
    patient = conn.execute('SELECT * FROM patients WHERE id = ?', (patient_id,)).fetchone()
    doctor = conn.execute('SELECT * FROM doctors WHERE id = ?', (doctor_id,)).fetchone()
    if not patient or not doctor:
        conn.close()
        return {'success': False, 'message': 'Patient or doctor not found'}

    if not eligible(conn,patient_id,doctor_id,appointment_date,appointment_time):
        _conflict(conn,patient_id,doctor_id)
        conn.close()
        return {'success': False, 'message': 'This slot is already booked for the selected doctor'}

    token_number = conn.execute(
        'SELECT COALESCE(MAX(token_number), 0) + 1 FROM appointments WHERE doctor_id = ? AND appointment_date = ?',
        (doctor_id, appointment_date),
    ).fetchone()[0]
    appointment_id = 'APT' + uuid4().hex[:16]
    visit_type = 'Follow-up' if patient['status'] == 'follow-up' else 'New'
    insight = 'Slot reserved successfully with no overlap detected'

    conn.execute(
        '''
        INSERT INTO appointments(
            appointment_id, patient_id, patient_name, doctor_id, doctor_name, department_id,
            department, appointment_date, appointment_time, token_number, status, visit_type,
            reason_for_visit, notes, booking_source, ai_insight, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        (
            appointment_id,
            patient['id'],
            patient_name or patient['full_name'],
            doctor['id'],
            doctor['full_name'],
            doctor['department_id'],
            doctor['department'],
            appointment_date,
            appointment_time,
            token_number,
            'Booked',
            visit_type,
            patient['symptoms'],
            patient['diagnosis_summary'],
            'Patient Chatbot' if user_id else 'Reception',
            insight,
            now().isoformat(sep=' '),
        ),
    )
    notify(conn,'Doctor','Appointment booked',f"{appointment_id} - {appointment_date} {appointment_time}",doctor['id'])
    conn.commit()
    conn.close()
    return {
        'success': True,
        'message': 'Appointment created successfully',
        'requires_email': True,
        'email_to': patient['email'],
        'email_subject': 'Appointment Confirmation',
        'email_body': f"Your appointment with {doctor['full_name']} is booked for {appointment_date} at {appointment_time}.",
    }


def reschedule_appointment(appointment_id, new_date, new_time):
    if new_date and 'T' in str(new_date):
        new_date = str(new_date).split('T')[0]
    new_time = str(new_time).strip()[:5]
    is_valid, message = _validate_appointment_datetime(new_date, new_time)
    if not is_valid:
        return {'success': False, 'message': message}

    conn = get_db_connection()
    conn.execute('BEGIN IMMEDIATE')
    appointment = conn.execute('SELECT * FROM appointments WHERE id = ?', (appointment_id,)).fetchone()
    if not appointment:
        conn.close()
        return {'success': False, 'message': 'Appointment not found'}

    if appointment['status'].lower() in ('cancelled','no-show','completed'):
        conn.close()
        return {'success':False,'message':'Only open appointments can be rescheduled'}
    if not eligible(conn,appointment['patient_id'],appointment['doctor_id'],new_date,new_time,appointment_id):
        _conflict(conn,appointment['patient_id'],appointment['doctor_id'])
        conn.close()
        return {'success': False, 'message': 'Selected reschedule slot is not available'}

    conn.execute(
        '''
        UPDATE appointments
        SET appointment_date = ?, appointment_time = ?, status = 'Rescheduled',
            ai_insight = 'Schedule adjusted after doctor availability review'
        WHERE id = ?
        ''',
        (new_date, new_time, appointment_id),
    )
    notify(conn,'Doctor','Appointment rescheduled',f"{appointment['appointment_id']} · {new_date} {new_time}",appointment['doctor_id'])
    conn.commit()
    conn.close()
    return {'success': True, 'message': 'Appointment rescheduled'}


def get_doctors_list():
    conn = get_db_connection()
    doctors = conn.execute(
        '''
        SELECT
            id,
            doctor_id,
            full_name AS name,
            department,
            specialization,
            email,
            schedule,
            availability_status
        FROM doctors
        ORDER BY department, full_name
        '''
    ).fetchall()
    conn.close()
    return doctors
