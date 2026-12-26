from datetime import datetime
import re

from database.db_setup import get_db_connection
from services.audit_service import log_audit_event, ensure_audit_table


def _now():
    return datetime.now().isoformat(sep=' ')


def log_admin_action(admin_user_id, action_type, target_table=None, target_id=None, details=None):
    conn = get_db_connection()
    ensure_audit_table(conn)
    conn.execute(
        '''
        INSERT INTO admin_activity_logs(admin_user_id, action_type, target_table, target_id, details, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ''',
        (admin_user_id, action_type, target_table, str(target_id) if target_id is not None else None, details, _now()),
    )
    log_audit_event(
        user_id=admin_user_id,
        role='Admin',
        action=action_type,
        module=target_table or 'admin',
        description=details or (f'target_id={target_id}' if target_id is not None else ''),
        conn=conn,
    )
    conn.commit()
    conn.close()


def list_users(query='', role='', is_active=''):
    conn = get_db_connection()
    where = ['1=1']
    params = []
    if query:
        q = f'%{query.lower()}%'
        where.append('(lower(username) LIKE ? OR lower(full_name) LIKE ? OR lower(email) LIKE ?)')
        params.extend([q, q, q])
    if role:
        where.append('role = ?')
        params.append(role)
    if str(is_active) in ('0', '1'):
        where.append('is_active = ?')
        params.append(int(is_active))

    rows = conn.execute(
        f'''
        SELECT id, username, email, role, full_name, contact, is_active, last_active
        FROM users
        WHERE {' AND '.join(where)}
        ORDER BY role, full_name
        LIMIT 500
        ''',
        params,
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_user_status(user_id, is_active, admin_user_id=None):
    conn = get_db_connection()
    row = conn.execute('SELECT id, username FROM users WHERE id = ?', (user_id,)).fetchone()
    if not row:
        conn.close()
        return {'success': False, 'message': 'User not found'}
    conn.execute('UPDATE users SET is_active = ? WHERE id = ?', (1 if is_active else 0, user_id))
    conn.commit()
    conn.close()
    log_admin_action(admin_user_id, 'USER_STATUS_UPDATE', 'users', user_id, f'is_active={1 if is_active else 0}')
    return {'success': True, 'message': f'User {row["username"]} status updated'}


def update_user_role(user_id, role, admin_user_id=None):
    allowed_roles = {'Patient', 'Doctor', 'Administrator', 'Lab', 'Receptionist', 'Inventory Staff'}
    if role not in allowed_roles:
        return {'success': False, 'message': 'Invalid role'}
    conn = get_db_connection()
    row = conn.execute('SELECT id, username FROM users WHERE id = ?', (user_id,)).fetchone()
    if not row:
        conn.close()
        return {'success': False, 'message': 'User not found'}
    conn.execute('UPDATE users SET role = ? WHERE id = ?', (role, user_id))
    conn.commit()
    conn.close()
    log_admin_action(admin_user_id, 'USER_ROLE_UPDATE', 'users', user_id, f'role={role}')
    return {'success': True, 'message': f'Role updated to {role}'}


def delete_user(user_id, admin_user_id=None):
    conn = get_db_connection()
    row = conn.execute('SELECT id, username FROM users WHERE id = ?', (user_id,)).fetchone()
    if not row:
        conn.close()
        return {'success': False, 'message': 'User not found'}
    conn.execute('UPDATE users SET is_active = 0 WHERE id = ?', (user_id,))
    conn.commit()
    conn.close()
    log_admin_action(admin_user_id, 'USER_DEACTIVATED', 'users', user_id, 'Soft deactivated from admin')
    return {'success': True, 'message': f'User {row["username"]} deactivated'}


def list_department_stats():
    conn = get_db_connection()
    rows = conn.execute(
        '''
        SELECT d.id, d.department_code, d.name, d.floor, d.extension,
               (SELECT COUNT(*) FROM doctors dr WHERE dr.department_id = d.id) AS doctor_count,
               (SELECT COUNT(*) FROM patients p WHERE p.assigned_department_id = d.id) AS patient_count
        FROM departments d
        ORDER BY d.name
        '''
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def create_department(department_code, name, floor='', extension='', description='', admin_user_id=None):
    conn = get_db_connection()
    existing = conn.execute(
        'SELECT id FROM departments WHERE lower(name) = ? OR lower(department_code) = ?',
        (name.lower(), department_code.lower()),
    ).fetchone()
    if existing:
        conn.close()
        return {'success': False, 'message': 'Department already exists'}
    cur = conn.execute(
        '''
        INSERT INTO departments(department_code, name, floor, extension, description)
        VALUES (?, ?, ?, ?, ?)
        ''',
        (department_code, name, floor, extension, description),
    )
    dep_id = cur.lastrowid
    conn.commit()
    conn.close()
    log_admin_action(admin_user_id, 'DEPARTMENT_CREATED', 'departments', dep_id, name)
    return {'success': True, 'message': 'Department created', 'department_id': dep_id}


def update_department(dep_id, name=None, floor=None, extension=None, description=None, admin_user_id=None):
    conn = get_db_connection()
    row = conn.execute('SELECT * FROM departments WHERE id = ?', (dep_id,)).fetchone()
    if not row:
        conn.close()
        return {'success': False, 'message': 'Department not found'}
    conn.execute(
        '''
        UPDATE departments
        SET name = ?, floor = ?, extension = ?, description = ?
        WHERE id = ?
        ''',
        (
            name if name is not None else row['name'],
            floor if floor is not None else row['floor'],
            extension if extension is not None else row['extension'],
            description if description is not None else row['description'],
            dep_id,
        ),
    )
    conn.commit()
    conn.close()
    log_admin_action(admin_user_id, 'DEPARTMENT_UPDATED', 'departments', dep_id, f'name={name or row["name"]}')
    return {'success': True, 'message': 'Department updated'}


def delete_department(dep_id, admin_user_id=None):
    conn = get_db_connection()
    row = conn.execute('SELECT id, name FROM departments WHERE id = ?', (dep_id,)).fetchone()
    if not row:
        conn.close()
        return {'success': False, 'message': 'Department not found'}
    doctor_count = conn.execute('SELECT COUNT(*) FROM doctors WHERE department_id = ?', (dep_id,)).fetchone()[0]
    patient_count = conn.execute('SELECT COUNT(*) FROM patients WHERE assigned_department_id = ?', (dep_id,)).fetchone()[0]
    if doctor_count or patient_count:
        conn.close()
        return {'success': False, 'message': 'Cannot delete department with assigned doctors/patients'}
    conn.execute('DELETE FROM departments WHERE id = ?', (dep_id,))
    conn.commit()
    conn.close()
    log_admin_action(admin_user_id, 'DEPARTMENT_DELETED', 'departments', dep_id, row['name'])
    return {'success': True, 'message': 'Department deleted'}


def list_doctors_with_load(query=''):
    conn = get_db_connection()
    where = '1=1'
    params = []
    if query:
        where = '(lower(d.full_name) LIKE ? OR lower(d.department) LIKE ? OR lower(d.specialization) LIKE ?)'
        q = f'%{query.lower()}%'
        params = [q, q, q]
    rows = conn.execute(
        f'''
        SELECT d.id, d.doctor_id, d.full_name, d.department, d.specialization, d.shift_start, d.shift_end,
               d.availability_status, d.phone, d.email,
               (SELECT COUNT(*) FROM patients p WHERE p.assigned_doctor_id = d.id) AS patient_load
        FROM doctors d
        WHERE {where}
        ORDER BY d.department, d.full_name
        ''',
        params,
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_doctor_shift(doctor_id, shift_start=None, shift_end=None, availability_status=None, admin_user_id=None):
    conn = get_db_connection()
    row = conn.execute('SELECT id, full_name, shift_start, shift_end, availability_status FROM doctors WHERE id = ?', (doctor_id,)).fetchone()
    if not row:
        conn.close()
        return {'success': False, 'message': 'Doctor not found'}
    conn.execute(
        '''
        UPDATE doctors
        SET shift_start = ?, shift_end = ?, availability_status = ?
        WHERE id = ?
        ''',
        (
            shift_start if shift_start else row['shift_start'],
            shift_end if shift_end else row['shift_end'],
            availability_status if availability_status else row['availability_status'],
            doctor_id,
        ),
    )
    conn.commit()
    conn.close()
    log_admin_action(admin_user_id, 'DOCTOR_SHIFT_UPDATED', 'doctors', doctor_id, f'{shift_start}-{shift_end}')
    return {'success': True, 'message': f'Shift updated for {row["full_name"]}'}


def _normalize_time(value):
    if not value:
        return value
    v = str(value).strip()
    if len(v) >= 5:
        return v[:5]
    return v


def list_appointments_for_admin(filters=None):
    filters = filters or {}
    conn = get_db_connection()
    where = ['1=1']
    params = []
    if filters.get('doctor'):
        where.append("lower(trim(COALESCE(doc.full_name, doc.name, a.doctor_name, ''))) LIKE ?")
        params.append(f"%{filters['doctor'].lower()}%")
    if filters.get('patient'):
        where.append("lower(trim(COALESCE(p.full_name, p.name, a.patient_name, ''))) LIKE ?")
        params.append(f"%{filters['patient'].lower()}%")
    if filters.get('department'):
        where.append("lower(trim(COALESCE(dep.name, a.department, doc.department, ''))) LIKE ?")
        params.append(f"%{filters['department'].lower()}%")
    if filters.get('date'):
        where.append('date(a.appointment_date) = date(?)')
        params.append(filters['date'])
    elif filters.get('today'):
        where.append("date(a.appointment_date) = date('now','localtime')")
    if filters.get('status'):
        where.append('a.status = ?')
        params.append(filters['status'])

    rows = conn.execute(
        f'''
        SELECT
            a.id,
            a.id AS appointment_id,
            COALESCE(p.patient_id, a.patient_id, p.id) AS patient_id,
            COALESCE(p.full_name, p.name, a.patient_name, '-') AS patient_name,
            a.doctor_id,
            COALESCE(doc.full_name, doc.name, a.doctor_name, '-') AS doctor_name,
            COALESCE(dep.name, a.department, doc.department, '-') AS department_name,
            COALESCE(doc.specialization, '-') AS specialization,
            a.appointment_date,
            a.appointment_time,
            a.status,
            a.reason_for_visit,
            a.notes
        FROM appointments a
        LEFT JOIN patients p ON p.id = a.patient_id
        LEFT JOIN doctors doc ON doc.id = a.doctor_id
        LEFT JOIN departments dep ON dep.id = doc.department_id
        WHERE {' AND '.join(where)}
        ORDER BY COALESCE(dep.name, a.department, doc.department, '-'), COALESCE(doc.full_name, doc.name, a.doctor_name, '-'), a.appointment_time
        ''',
        params,
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def admin_update_appointment(appointment_id, status=None, appointment_date=None, appointment_time=None, notes='', admin_user_id=None):
    conn = get_db_connection()
    conn.execute('BEGIN IMMEDIATE')
    row = conn.execute('SELECT * FROM appointments WHERE id = ?', (appointment_id,)).fetchone()
    if not row:
        conn.close()
        return {'success': False, 'message': 'Appointment not found'}
    new_date = appointment_date or row['appointment_date']
    new_time = _normalize_time(appointment_time or row['appointment_time'])
    new_status = status or row['status']

    from agents.appointment_policy import eligible, notify
    changed = (new_date,new_time)!=(row['appointment_date'],row['appointment_time'])
    if changed and not eligible(conn,row['patient_id'],row['doctor_id'],new_date,new_time,appointment_id):
        conn.close()
        return {'success': False, 'message': 'Double booking conflict for doctor schedule'}

    conn.execute(
        '''
        UPDATE appointments
        SET status = ?, appointment_date = ?, appointment_time = ?, notes = ?, ai_insight = ?
        WHERE id = ?
        ''',
        (
            new_status,
            new_date,
            new_time,
            notes or row['notes'],
            f'Updated by admin: {new_status}',
            appointment_id,
        ),
    )
    if changed or new_status!=row['status']:
        message=f"{row['appointment_id']} - {new_status} - {new_date} {new_time}"
        notify(conn,'Patient','Appointment updated',message,row['patient_id'])
        notify(conn,'Doctor','Appointment updated',message,row['doctor_id'])
    conn.commit()
    conn.close()
    log_admin_action(admin_user_id, 'APPOINTMENT_UPDATED', 'appointments', appointment_id, f'status={new_status}')
    return {'success': True, 'message': 'Appointment updated successfully'}


def search_patients_admin(query=''):
    conn = get_db_connection()
    q = f'%{(query or "").strip().lower()}%'
    rows = conn.execute(
        '''
        SELECT p.id, p.patient_id, p.full_name, p.age, p.gender, p.status, p.department,
               p.symptoms, p.diagnosis_summary, p.registration_date,
               d.full_name AS doctor_name
        FROM patients p
        LEFT JOIN doctors d ON d.id = p.assigned_doctor_id
        WHERE lower(p.full_name) LIKE ? OR lower(p.patient_id) LIKE ? OR lower(p.phone) LIKE ? OR lower(p.email) LIKE ?
        ORDER BY p.full_name
        LIMIT 300
        ''',
        (q, q, q, q),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_patient_history_snapshot(patient_query):
    conn = get_db_connection()
    q = f'%{(patient_query or "").strip().lower()}%'
    patient = conn.execute(
        '''
        SELECT id, patient_id, full_name, age, gender, department, diagnosis_summary
        FROM patients
        WHERE lower(full_name) LIKE ? OR lower(patient_id) LIKE ?
        ORDER BY id DESC
        LIMIT 1
        ''',
        (q, q),
    ).fetchone()
    if not patient:
        conn.close()
        return None
    appointments = conn.execute(
        '''
        SELECT appointment_date, appointment_time, status, doctor_name, department
        FROM appointments
        WHERE patient_id = ?
        ORDER BY appointment_date DESC, appointment_time DESC
        LIMIT 8
        ''',
        (patient['id'],),
    ).fetchall()
    reports = conn.execute(
        '''
        SELECT COALESCE(report_title, title) AS title, report_date, status
        FROM reports
        WHERE patient_id = ?
        ORDER BY report_date DESC, id DESC
        LIMIT 8
        ''',
        (patient['id'],),
    ).fetchall()
    conn.close()
    return {
        'patient': dict(patient),
        'appointments': [dict(r) for r in appointments],
        'reports': [dict(r) for r in reports],
    }


def get_inventory_alerts(limit=None):
    conn = get_db_connection()
    # Keep reorder thresholds usable for alert calculations.
    conn.execute(
        '''
        UPDATE inventory_items
        SET reorder_level = COALESCE(NULLIF(reorder_level, 0), NULLIF(min_stock_level, 0), 10)
        WHERE reorder_level IS NULL OR reorder_level <= 0
        '''
    )
    params = ()
    query = '''
        SELECT
            item_name,
            CAST(COALESCE(quantity, 0) AS INTEGER) AS stock_level,
            CAST(COALESCE(NULLIF(reorder_level, 0), NULLIF(min_stock_level, 0), 10) AS INTEGER) AS reorder_level,
            CASE
                WHEN CAST(COALESCE(quantity, 0) AS INTEGER) <= CAST(COALESCE(NULLIF(reorder_level, 0), NULLIF(min_stock_level, 0), 10) AS INTEGER) THEN 'Critical'
                ELSE 'Normal'
            END AS status
        FROM inventory_items
        WHERE CAST(COALESCE(quantity, 0) AS INTEGER) <= CAST(COALESCE(NULLIF(reorder_level, 0), NULLIF(min_stock_level, 0), 10) AS INTEGER)
        ORDER BY item_name ASC
    '''
    if isinstance(limit, int) and limit > 0:
        query += ' LIMIT ?'
        params = (limit,)
    rows = conn.execute(query, params).fetchall()
    conn.commit()
    conn.close()
    return [dict(r) for r in rows]


def get_low_stock_items(limit=20):
    # Backward-compatible helper used by chatbot and other admin modules.
    return get_inventory_alerts(limit=limit)


def get_admin_analytics():
    conn = get_db_connection()
    today = datetime.now().date().isoformat()
    total_patients = conn.execute('SELECT COUNT(*) FROM patients').fetchone()[0]
    total_doctors = conn.execute('SELECT COUNT(*) FROM doctors').fetchone()[0]
    appointments_today = conn.execute('SELECT COUNT(*) FROM appointments WHERE appointment_date = ?', (today,)).fetchone()[0]
    pending_lab_reports = conn.execute("SELECT COUNT(*) FROM lab_test_requests WHERE workflow_status IN ('Requested','Sample Collected','In Processing')").fetchone()[0]
    low_stock_items = conn.execute(
        '''
        SELECT COUNT(*)
        FROM inventory_items
        WHERE CAST(COALESCE(quantity, 0) AS INTEGER) <= CAST(COALESCE(NULLIF(reorder_level, 0), NULLIF(min_stock_level, 0), 10) AS INTEGER) + 5
        '''
    ).fetchone()[0]
    bed = conn.execute("SELECT COUNT(*) AS total, SUM(CASE WHEN status = 'Occupied' THEN 1 ELSE 0 END) AS occupied FROM beds").fetchone()
    bed_total = bed['total'] or 0
    bed_occupied = bed['occupied'] or 0
    occupancy_pct = round((bed_occupied / bed_total) * 100, 2) if bed_total else 0.0

    logs = conn.execute(
        '''
        SELECT id, action_type, target_table, target_id, details, created_at
        FROM admin_activity_logs
        ORDER BY created_at DESC, id DESC
        LIMIT 50
        '''
    ).fetchall()
    conn.close()
    return {
        'total_patients': total_patients,
        'total_doctors': total_doctors,
        'appointments_today': appointments_today,
        'pending_lab_reports': pending_lab_reports,
        'low_stock_items': low_stock_items,
        'bed_occupancy_pct': occupancy_pct,
        'bed_total': bed_total,
        'bed_occupied': bed_occupied,
        'activity_logs': [dict(r) for r in logs],
    }


def parse_shift_from_text(message):
    msg = message or ''
    # Supports "09:00 to 17:00" or "9:00-17:00"
    m = re.search(r'(\d{1,2}:\d{2})\s*(?:to|-)\s*(\d{1,2}:\d{2})', msg)
    if not m:
        return None, None
    return _normalize_time(m.group(1)), _normalize_time(m.group(2))
