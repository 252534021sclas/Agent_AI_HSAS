from datetime import datetime, timedelta
import re

from database.db_setup import get_db_connection


FLOW_STAGES = [
    'Registered',
    'Waiting',
    'Called for consultation',
    'In consultation',
    'Sent to lab',
    'In lab',
    'Waiting for report',
    'Sent to pharmacy',
    'Admitted',
    'Discharged',
    'Completed / exited',
]

ALLOWED_STAGE_MOVES = {
    'Registered': {'Waiting', 'Called for consultation'},
    'Waiting': {'Called for consultation', 'In consultation'},
    'Called for consultation': {'In consultation'},
    'In consultation': {'Sent to lab', 'Sent to pharmacy', 'Admitted', 'Discharged', 'Completed / exited', 'Waiting'},
    'Sent to lab': {'In lab'},
    'In lab': {'Waiting for report', 'In consultation'},
    'Waiting for report': {'In consultation', 'Sent to pharmacy', 'Admitted', 'Discharged'},
    'Sent to pharmacy': {'Completed / exited', 'Admitted', 'Discharged'},
    'Admitted': {'Discharged'},
    'Discharged': {'Completed / exited'},
    'Completed / exited': set(),
}

STAGE_LOCATION = {
    'Registered': 'reception',
    'Waiting': 'waiting hall',
    'Called for consultation': 'consultation room',
    'In consultation': 'consultation room',
    'Sent to lab': 'lab',
    'In lab': 'lab',
    'Waiting for report': 'lab',
    'Sent to pharmacy': 'pharmacy',
    'Admitted': 'ward',
    'Discharged': 'discharge desk',
    'Completed / exited': 'exit',
}

ROUTING_RULES = [
    ('chest pain', 'Cardiology', 'Urgent'),
    ('fever', 'General Medicine', 'Normal'),
    ('skin', 'Dermatology', 'Normal'),
    ('migraine', 'Neurology', 'Normal'),
    ('asthma', 'Pulmonology', 'Urgent'),
]

EMERGENCY_KEYWORDS = {
    'chest pain', 'unconscious', 'stroke', 'heart attack', 'heavy bleeding', 'seizure', 'critical'
}


def _now():
    return datetime.now().isoformat(sep=' ')


def _today():
    return datetime.now().date().isoformat()


def _ensure_schema(conn):
    conn.executescript(
        '''
        CREATE TABLE IF NOT EXISTS patient_flow_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT UNIQUE NOT NULL,
            patient_id INTEGER,
            patient_name TEXT NOT NULL,
            age INTEGER,
            gender TEXT,
            symptoms TEXT,
            department TEXT NOT NULL,
            priority_level TEXT NOT NULL DEFAULT 'Normal',
            entry_type TEXT NOT NULL,
            appointment_id INTEGER,
            doctor_id INTEGER,
            current_status TEXT NOT NULL DEFAULT 'Registered',
            current_location TEXT NOT NULL DEFAULT 'reception',
            queue_number INTEGER,
            emergency_flag INTEGER NOT NULL DEFAULT 0,
            escalation_reason TEXT,
            escalation_time TEXT,
            waiting_since TEXT,
            arrival_time TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS patient_flow_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_flow_entry_id INTEGER NOT NULL,
            token TEXT NOT NULL,
            department TEXT NOT NULL,
            queue_type TEXT NOT NULL DEFAULT 'normal',
            queue_number INTEGER NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            called_at TEXT,
            completed_at TEXT,
            estimated_wait_minutes INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS patient_flow_transitions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_flow_entry_id INTEGER NOT NULL,
            token TEXT NOT NULL,
            from_stage TEXT,
            to_stage TEXT NOT NULL,
            from_location TEXT,
            to_location TEXT NOT NULL,
            updated_by_user_id INTEGER,
            updated_by_role TEXT,
            action_source TEXT NOT NULL DEFAULT 'dashboard',
            notes TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS flow_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_type TEXT NOT NULL,
            severity TEXT NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            department TEXT,
            token TEXT,
            patient_flow_entry_id INTEGER,
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS bed_allocations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_flow_entry_id INTEGER NOT NULL,
            token TEXT NOT NULL,
            bed_id INTEGER NOT NULL,
            ward_name TEXT NOT NULL,
            allocated_at TEXT NOT NULL,
            released_at TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            notes TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_pf_entries_status ON patient_flow_entries(current_status, department, priority_level);
        CREATE INDEX IF NOT EXISTS idx_pf_queue_dept_active ON patient_flow_queue(department, is_active, queue_number);
        CREATE INDEX IF NOT EXISTS idx_pf_transitions_token ON patient_flow_transitions(token, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_pf_alerts_unread ON flow_alerts(is_read, severity, created_at DESC);
        '''
    )
    conn.commit()


def _ensure_runtime_ready():
    conn = get_db_connection()
    _ensure_schema(conn)
    _ensure_seed_data(conn)
    conn.close()


def _next_token(conn):
    rows = conn.execute("SELECT token FROM patient_flow_entries WHERE token LIKE 'PF%'").fetchall()
    max_no = 0
    for r in rows:
        m = re.search(r'PF(\d+)', r['token'])
        if m:
            max_no = max(max_no, int(m.group(1)))
    return f"PF{max_no + 1:03d}"


def _ensure_seed_data(conn):
    count = conn.execute('SELECT COUNT(*) AS c FROM patient_flow_entries').fetchone()['c']
    if count > 0:
        return
    patients = conn.execute(
        '''
        SELECT id, full_name, age, gender, symptoms, department
        FROM patients
        ORDER BY id
        LIMIT 10
        '''
    ).fetchall()
    if not patients:
        return
    seed_stages = ['Waiting', 'Called for consultation', 'In consultation', 'Sent to lab', 'In lab', 'Waiting for report', 'Sent to pharmacy', 'Admitted', 'Discharged', 'Completed / exited']
    for idx, p in enumerate(patients, start=1):
        stage = seed_stages[idx % len(seed_stages)]
        dep, pr = _route_department(p['symptoms'], p['department'])
        emergency = 1 if idx in (2, 7) else 0
        token = _next_token(conn)
        queue_no = _next_queue_number(conn, dep)
        now = _now()
        arrival = (datetime.now() - timedelta(minutes=idx * 11)).isoformat(sep=' ')
        entry_id = conn.execute(
            '''
            INSERT INTO patient_flow_entries(
                token, patient_id, patient_name, age, gender, symptoms, department, priority_level, entry_type,
                appointment_id, doctor_id, current_status, current_location, queue_number, emergency_flag,
                escalation_reason, escalation_time, waiting_since, arrival_time, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'walk-in', NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (
                token, p['id'], p['full_name'], p['age'], p['gender'], p['symptoms'], dep, 'Urgent' if emergency else pr,
                stage, STAGE_LOCATION.get(stage, 'reception'), queue_no, emergency,
                'Seed emergency' if emergency else None, now if emergency else None,
                arrival, arrival, now, now,
            ),
        ).lastrowid
        conn.execute(
            '''
            INSERT INTO patient_flow_queue(
                patient_flow_entry_id, token, department, queue_type, queue_number, is_active,
                called_at, completed_at, estimated_wait_minutes, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (
                entry_id, token, dep, _queue_type('Urgent' if emergency else pr, emergency), queue_no,
                0 if stage in ('Admitted', 'Discharged', 'Completed / exited') else 1,
                now if stage in ('Called for consultation', 'In consultation') else None,
                now if stage in ('In consultation', 'Admitted', 'Discharged', 'Completed / exited') else None,
                max((queue_no - 1) * 8, 0), now, now,
            ),
        )
        conn.execute(
            '''
            INSERT INTO patient_flow_transitions(
                patient_flow_entry_id, token, from_stage, to_stage, from_location, to_location,
                updated_by_user_id, updated_by_role, action_source, notes, created_at
            )
            VALUES (?, ?, NULL, ?, NULL, ?, NULL, 'System', 'seed', 'Seeded patient flow state', ?)
            ''',
            (entry_id, token, stage, STAGE_LOCATION.get(stage, 'reception'), now),
        )
        if emergency:
            _create_alert(conn, 'EMERGENCY_PATIENT', 'Critical', 'Emergency patient arrived', f'{p["full_name"]} ({token}) is emergency.', dep, token, entry_id)
    conn.commit()


def _route_department(symptoms='', requested_department=None):
    if requested_department:
        return requested_department, 'Normal'
    low = (symptoms or '').lower()
    for kw, dept, pr in ROUTING_RULES:
        if kw in low:
            return dept, pr
    return 'General Medicine', 'Normal'


def _is_emergency(symptoms):
    low = (symptoms or '').lower()
    return any(k in low for k in EMERGENCY_KEYWORDS)


def _queue_type(priority, emergency):
    if emergency:
        return 'emergency'
    if str(priority or '').lower() == 'urgent':
        return 'priority'
    return 'normal'


def _next_queue_number(conn, department):
    row = conn.execute(
        'SELECT COALESCE(MAX(queue_number), 0) + 1 AS n FROM patient_flow_queue WHERE department = ? AND is_active = 1',
        (department,),
    ).fetchone()
    return int(row['n']) if row else 1


def _create_alert(conn, alert_type, severity, title, message, department=None, token=None, entry_id=None):
    conn.execute(
        '''
        INSERT INTO flow_alerts(alert_type, severity, title, message, department, token, patient_flow_entry_id, is_read, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
        ''',
        (alert_type, severity, title, message, department, token, entry_id, _now()),
    )


def _load_entry_by_token(conn, token):
    return conn.execute(
        'SELECT * FROM patient_flow_entries WHERE upper(token) = upper(?) ORDER BY id DESC LIMIT 1',
        (token,),
    ).fetchone()


def _record_transition(conn, entry, from_stage, to_stage, user_id=None, role='System', source='dashboard', notes=''):
    from_loc = STAGE_LOCATION.get(from_stage, entry['current_location']) if from_stage else None
    to_loc = STAGE_LOCATION.get(to_stage, entry['current_location'])
    conn.execute(
        '''
        INSERT INTO patient_flow_transitions(
            patient_flow_entry_id, token, from_stage, to_stage, from_location, to_location,
            updated_by_user_id, updated_by_role, action_source, notes, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        (entry['id'], entry['token'], from_stage, to_stage, from_loc, to_loc, user_id, role, source, notes, _now()),
    )
    return to_loc


def register_patient_entry(
    patient_name,
    age=None,
    gender=None,
    symptoms='',
    department=None,
    priority='Normal',
    entry_type='walk-in',
    patient_id=None,
    doctor_id=None,
    appointment_id=None,
    actor_user_id=None,
    actor_role='Administrator',
):
    _ensure_runtime_ready()
    conn = get_db_connection()
    if not patient_name:
        conn.close()
        return {'success': False, 'message': 'Patient name is required.'}
    dup = conn.execute(
        '''
        SELECT token FROM patient_flow_entries
        WHERE lower(patient_name)=lower(?) AND current_status NOT IN ('Discharged','Completed / exited')
        ORDER BY id DESC LIMIT 1
        ''',
        (patient_name,),
    ).fetchone()
    if dup:
        conn.close()
        return {'success': False, 'message': f'Patient already active with token {dup["token"]}.'}

    routed_dept, routed_priority = _route_department(symptoms, department)
    final_priority = priority or routed_priority
    emergency = 1 if _is_emergency(symptoms) else 0
    if emergency:
        final_priority = 'Urgent'
    token = _next_token(conn)
    queue_no = _next_queue_number(conn, routed_dept)
    now = _now()

    entry_id = conn.execute(
        '''
        INSERT INTO patient_flow_entries(
            token, patient_id, patient_name, age, gender, symptoms, department, priority_level, entry_type,
            appointment_id, doctor_id, current_status, current_location, queue_number, emergency_flag,
            escalation_reason, escalation_time, waiting_since, arrival_time, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Registered', 'reception', ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        (
            token, patient_id, patient_name, age, gender, symptoms, routed_dept, final_priority, entry_type,
            appointment_id, doctor_id, queue_no, emergency,
            'Emergency symptom keyword detected' if emergency else None, now if emergency else None,
            now, now, now, now,
        ),
    ).lastrowid

    conn.execute(
        '''
        INSERT INTO patient_flow_queue(
            patient_flow_entry_id, token, department, queue_type, queue_number, is_active,
            called_at, completed_at, estimated_wait_minutes, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, 1, NULL, NULL, ?, ?, ?)
        ''',
        (entry_id, token, routed_dept, _queue_type(final_priority, emergency), queue_no, max((queue_no - 1) * 8, 0), now, now),
    )

    conn.execute(
        '''
        INSERT INTO patient_flow_transitions(
            patient_flow_entry_id, token, from_stage, to_stage, from_location, to_location,
            updated_by_user_id, updated_by_role, action_source, notes, created_at
        )
        VALUES (?, ?, NULL, 'Registered', NULL, 'reception', ?, ?, 'dashboard', ?, ?)
        ''',
        (entry_id, token, actor_user_id, actor_role, f'{entry_type} entry created', now),
    )
    if emergency:
        _create_alert(conn, 'EMERGENCY_PATIENT', 'Critical', 'Emergency patient arrived', f'{patient_name} ({token}) needs urgent attention.', routed_dept, token, entry_id)
    conn.commit()
    conn.close()
    return {
        'success': True,
        'message': f'Patient {patient_name} registered with token {token} in {routed_dept} queue.',
        'token': token,
    }


def transition_patient_stage(token, new_stage, actor_user_id=None, actor_role='Administrator', action_source='dashboard', notes=''):
    _ensure_runtime_ready()
    conn = get_db_connection()
    entry = _load_entry_by_token(conn, token)
    if not entry:
        conn.close()
        return {'success': False, 'message': f'Patient token {token} not found.'}
    if new_stage not in FLOW_STAGES:
        conn.close()
        return {'success': False, 'message': 'Invalid stage.'}
    if entry['current_status'] == new_stage:
        conn.close()
        return {'success': False, 'message': f'{token} is already in stage {new_stage}.'}
    if new_stage not in ALLOWED_STAGE_MOVES.get(entry['current_status'], set()):
        conn.close()
        return {'success': False, 'message': f'Invalid transition from {entry["current_status"]} to {new_stage}.'}
    if new_stage == 'Discharged' and entry['current_status'] not in ('Admitted', 'In consultation', 'Sent to pharmacy', 'Waiting for report'):
        conn.close()
        return {'success': False, 'message': 'Cannot discharge before consultation/admission flow.'}

    to_location = _record_transition(conn, entry, entry['current_status'], new_stage, actor_user_id, actor_role, action_source, notes)
    if new_stage in ('In consultation', 'Admitted', 'Discharged', 'Completed / exited'):
        conn.execute(
            "UPDATE patient_flow_queue SET is_active = 0, completed_at = ?, updated_at = ? WHERE patient_flow_entry_id = ? AND is_active = 1",
            (_now(), _now(), entry['id']),
        )
    if new_stage in ('Called for consultation', 'In consultation'):
        conn.execute(
            "UPDATE patient_flow_queue SET called_at = COALESCE(called_at, ?), updated_at = ? WHERE patient_flow_entry_id = ?",
            (_now(), _now(), entry['id']),
        )
    conn.execute(
        '''
        UPDATE patient_flow_entries
        SET current_status = ?, current_location = ?, updated_at = ?
        WHERE id = ?
        ''',
        (new_stage, to_location, _now(), entry['id']),
    )
    if new_stage == 'Sent to lab':
        _create_alert(conn, 'LAB_TRANSITION', 'Info', 'Patient sent to lab', f'{entry["patient_name"]} ({entry["token"]}) moved to lab.', entry['department'], entry['token'], entry['id'])
    conn.commit()
    conn.close()
    return {'success': True, 'message': f'{entry["token"]} moved to {new_stage}.', 'token': entry['token']}


def call_next_patient(department, actor_user_id=None, actor_role='Administrator'):
    _ensure_runtime_ready()
    conn = get_db_connection()
    nxt = conn.execute(
        '''
        SELECT e.token
        FROM patient_flow_queue q
        JOIN patient_flow_entries e ON e.id = q.patient_flow_entry_id
        WHERE q.department = ? AND q.is_active = 1
          AND e.current_status IN ('Registered','Waiting')
        ORDER BY CASE q.queue_type WHEN 'emergency' THEN 1 WHEN 'priority' THEN 2 ELSE 3 END, q.queue_number ASC
        LIMIT 1
        ''',
        (department,),
    ).fetchone()
    conn.close()
    if not nxt:
        return {'success': False, 'message': f'No waiting patients in {department} queue.'}
    return transition_patient_stage(nxt['token'], 'Called for consultation', actor_user_id, actor_role, 'dashboard', f'Next patient called in {department}.')


def get_flow_entries(search=None, department=None, status=None):
    _ensure_runtime_ready()
    conn = get_db_connection()
    where = ['1=1']
    params = []
    if search:
        where.append('(lower(token) LIKE ? OR lower(patient_name) LIKE ?)')
        params.extend([f"%{search.lower()}%", f"%{search.lower()}%"])
    if department:
        where.append('department = ?')
        params.append(department)
    if status:
        where.append('current_status = ?')
        params.append(status)
    rows = conn.execute(
        f'''
        SELECT id, token, patient_name, age, gender, symptoms, department, priority_level, entry_type,
               current_status, current_location, queue_number, emergency_flag, arrival_time, updated_at
        FROM patient_flow_entries
        WHERE {' AND '.join(where)}
        ORDER BY datetime(arrival_time) DESC, id DESC
        LIMIT 300
        ''',
        params,
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_department_queue(department=None):
    _ensure_runtime_ready()
    conn = get_db_connection()
    where = ['q.is_active = 1']
    params = []
    if department:
        where.append('q.department = ?')
        params.append(department)
    rows = conn.execute(
        f'''
        SELECT q.token, q.department, q.queue_type, q.queue_number, q.estimated_wait_minutes,
               e.patient_name, e.priority_level, e.current_status, e.current_location, e.arrival_time
        FROM patient_flow_queue q
        JOIN patient_flow_entries e ON e.id = q.patient_flow_entry_id
        WHERE {' AND '.join(where)}
        ORDER BY CASE q.queue_type WHEN 'emergency' THEN 1 WHEN 'priority' THEN 2 ELSE 3 END, q.queue_number ASC
        ''',
        params,
    ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        wait_minutes = int((datetime.now() - datetime.fromisoformat(str(r['arrival_time']))).total_seconds() // 60)
        item['wait_minutes'] = wait_minutes if wait_minutes > 0 else 0
        out.append(item)
    conn.close()
    return out


def get_flow_alerts(unread_only=False, limit=100):
    _ensure_runtime_ready()
    conn = get_db_connection()
    where = ['1=1']
    if unread_only:
        where.append('is_read = 0')
    rows = conn.execute(
        f'''
        SELECT id, alert_type, severity, title, message, department, token, is_read, created_at
        FROM flow_alerts
        WHERE {' AND '.join(where)}
        ORDER BY datetime(created_at) DESC, id DESC
        LIMIT ?
        ''',
        (limit,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_flow_timeline(token):
    _ensure_runtime_ready()
    conn = get_db_connection()
    rows = conn.execute(
        '''
        SELECT from_stage, to_stage, from_location, to_location, updated_by_role, action_source, notes, created_at
        FROM patient_flow_transitions
        WHERE token = ?
        ORDER BY datetime(created_at) ASC, id ASC
        ''',
        (token,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_patient_flow_stats():
    _ensure_runtime_ready()
    conn = get_db_connection()
    total_beds = conn.execute('SELECT COUNT(*) AS c FROM beds').fetchone()['c']
    occupied = conn.execute("SELECT COUNT(*) AS c FROM beds WHERE status='Occupied'").fetchone()['c']
    available = conn.execute("SELECT COUNT(*) AS c FROM beds WHERE status='Available'").fetchone()['c']
    maintenance = conn.execute("SELECT COUNT(*) AS c FROM beds WHERE status='Maintenance'").fetchone()['c']
    today_entries = conn.execute("SELECT COUNT(*) AS c FROM patient_flow_entries WHERE date(arrival_time)=?", (_today(),)).fetchone()['c']
    active_queue = conn.execute("SELECT COUNT(*) AS c FROM patient_flow_queue WHERE is_active=1").fetchone()['c']
    emergency = conn.execute("SELECT COUNT(*) AS c FROM patient_flow_entries WHERE emergency_flag=1 AND current_status NOT IN ('Discharged','Completed / exited')").fetchone()['c']
    in_consult = conn.execute("SELECT COUNT(*) AS c FROM patient_flow_entries WHERE current_status='In consultation'").fetchone()['c']
    in_lab = conn.execute("SELECT COUNT(*) AS c FROM patient_flow_entries WHERE current_status IN ('Sent to lab','In lab','Waiting for report')").fetchone()['c']
    admitted = conn.execute("SELECT COUNT(*) AS c FROM patient_flow_entries WHERE current_status='Admitted'").fetchone()['c']
    discharged = conn.execute("SELECT COUNT(*) AS c FROM patient_flow_entries WHERE current_status='Discharged'").fetchone()['c']
    avg_wait = conn.execute(
        '''
        SELECT AVG(
            CASE
                WHEN CAST((julianday('now') - julianday(arrival_time)) * 24 * 60 AS INTEGER) < 0 THEN 0
                ELSE CAST((julianday('now') - julianday(arrival_time)) * 24 * 60 AS INTEGER)
            END
        ) AS m
        FROM patient_flow_entries
        WHERE current_status IN ('Registered','Waiting','Called for consultation')
        '''
    ).fetchone()['m'] or 0
    conn.close()
    return {
        'total_beds': total_beds,
        'occupied': occupied,
        'available': available,
        'maintenance': maintenance,
        'today_entries': today_entries,
        'active_queue_count': active_queue,
        'emergency_patients': emergency,
        'in_consultation': in_consult,
        'in_lab': in_lab,
        'admitted': admitted,
        'discharged': discharged,
        'average_wait_minutes': int(avg_wait),
    }


def get_all_beds():
    _ensure_runtime_ready()
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM beds ORDER BY ward_name, bed_number').fetchall()
    conn.close()
    return rows


def get_beds_by_ward(ward_name):
    _ensure_runtime_ready()
    conn = get_db_connection()
    rows = conn.execute('SELECT * FROM beds WHERE ward_name = ? ORDER BY bed_number', (ward_name,)).fetchall()
    conn.close()
    return rows


def get_ward_summary():
    _ensure_runtime_ready()
    conn = get_db_connection()
    wards = conn.execute('SELECT DISTINCT ward_name FROM beds ORDER BY ward_name').fetchall()
    summary = []
    for w in wards:
        ward = w['ward_name']
        total = conn.execute('SELECT COUNT(*) AS c FROM beds WHERE ward_name=?', (ward,)).fetchone()['c']
        avail = conn.execute("SELECT COUNT(*) AS c FROM beds WHERE ward_name=? AND status='Available'", (ward,)).fetchone()['c']
        summary.append({'ward_name': ward, 'total_beds': total, 'available_beds': avail})
    conn.close()
    return summary


def allocate_bed_ai(patient_id, condition):
    _ensure_runtime_ready()
    conn = get_db_connection()
    available = conn.execute("SELECT * FROM beds WHERE status='Available' ORDER BY ward_name, bed_number").fetchall()
    if not available:
        conn.close()
        return {'success': False, 'message': 'No beds available'}
    want_icu = str(condition or '').lower() in {'critical', 'icu', 'intensive', 'urgent'}
    pick = None
    for bed in available:
        is_icu = 'icu' in str(bed['ward_name']).lower()
        if (want_icu and is_icu) or ((not want_icu) and (not is_icu)):
            pick = bed
            break
    pick = pick or available[0]
    conn.close()
    return {'success': True, 'bed_id': pick['id'], 'bed_number': pick['bed_number'], 'ward_name': pick['ward_name'], 'message': f"Recommended {pick['ward_name']} {pick['bed_number']}."}


def allocate_bed(bed_id, patient_id, estimated_discharge, ai_triggered=False):
    _ensure_runtime_ready()
    conn = get_db_connection()
    bed = conn.execute('SELECT * FROM beds WHERE id=?', (bed_id,)).fetchone()
    patient = conn.execute('SELECT * FROM patients WHERE id=?', (patient_id,)).fetchone() if patient_id else None
    if not bed or bed['status'] != 'Available':
        conn.close()
        return {'success': False, 'message': 'Bed not available'}
    if not patient:
        conn.close()
        return {'success': False, 'message': 'Patient not found'}
    entry = conn.execute("SELECT * FROM patient_flow_entries WHERE patient_id=? AND current_status NOT IN ('Discharged','Completed / exited') ORDER BY id DESC LIMIT 1", (patient_id,)).fetchone()
    if not entry:
        conn.close()
        reg = register_patient_entry(patient['full_name'], patient['age'], patient['gender'], patient['symptoms'] or 'Admission', patient['department'], 'Urgent' if ai_triggered else 'Normal', 'referral', patient['id'], patient['assigned_doctor_id'])
        if not reg['success']:
            return reg
        conn = get_db_connection()
        entry = _load_entry_by_token(conn, reg['token'])
    conn.execute('BEGIN IMMEDIATE')
    entry = _load_entry_by_token(conn, entry['token'])
    if conn.execute("SELECT 1 FROM beds WHERE (id=? AND status!='Available') OR patient_id=?", (bed_id,patient_id)).fetchone():
        conn.close()
        return {'success':False,'message':'Bed unavailable or patient already admitted.'}
    if entry['current_status'] != 'Admitted':
        location = _record_transition(conn, entry, entry['current_status'], 'Admitted', None, 'Doctor' if ai_triggered else 'Administrator', 'bed allocation', 'Bed assigned')
        conn.execute("UPDATE patient_flow_entries SET current_status='Admitted',current_location=?,updated_at=? WHERE id=?", (location,_now(),entry['id']))
        conn.execute("UPDATE patient_flow_queue SET is_active=0,completed_at=?,updated_at=? WHERE patient_flow_entry_id=? AND is_active=1", (_now(),_now(),entry['id']))
    conn.execute("UPDATE beds SET status='Occupied', patient_id=?, patient_name=?, admitted_date=?, estimated_discharge=?, ai_insight=? WHERE id=?", (patient['id'], patient['full_name'], _today(), estimated_discharge, 'Fast-track admission' if ai_triggered else 'Admission', bed_id))
    conn.execute("INSERT INTO bed_allocations(patient_flow_entry_id, token, bed_id, ward_name, allocated_at, released_at, status, notes) VALUES(?,?,?,?,?,NULL,'active',?)", (entry['id'], entry['token'], bed_id, bed['ward_name'], _now(), 'Allocated from patient flow'))
    conn.commit()
    conn.close()
    return {'success': True, 'message': 'Bed allocated and patient admitted.'}


def discharge_patient(bed_id):
    _ensure_runtime_ready()
    conn = get_db_connection()
    bed = conn.execute('SELECT * FROM beds WHERE id=?', (bed_id,)).fetchone()
    if not bed:
        conn.close()
        return {'success': False, 'message': 'Bed not found'}
    token = None
    if bed['patient_id']:
        e = conn.execute("SELECT token,id FROM patient_flow_entries WHERE patient_id=? AND current_status IN ('Admitted','Discharged') ORDER BY id DESC LIMIT 1", (bed['patient_id'],)).fetchone()
        if e:
            token = e['token']
            conn.execute("UPDATE bed_allocations SET status='released', released_at=? WHERE patient_flow_entry_id=? AND status='active'", (_now(), e['id']))
    conn.execute("UPDATE beds SET status='Available', patient_id=NULL, patient_name=NULL, admitted_date=NULL, estimated_discharge=NULL, ai_insight=NULL WHERE id=?", (bed_id,))
    conn.commit()
    conn.close()
    if token:
        transition_patient_stage(token, 'Discharged', notes='Discharged from bed management.')
    return {'success': True, 'message': 'Patient discharged, bed now available'}


def get_available_beds():
    _ensure_runtime_ready()
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM beds WHERE status='Available' ORDER BY ward_name, bed_number").fetchall()
    conn.close()
    return rows


def suggest_bed_allocation(patient_condition):
    return get_available_beds()[:5]


def find_patient_flow(patient_query):
    _ensure_runtime_ready()
    conn = get_db_connection()
    q = (patient_query or '').strip()
    row = None
    if re.match(r'^PF\d+$', q, re.IGNORECASE):
        row = _load_entry_by_token(conn, q)
    if not row:
        row = conn.execute("SELECT * FROM patient_flow_entries WHERE lower(patient_name) LIKE ? ORDER BY id DESC LIMIT 1", (f"%{q.lower()}%",)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_waiting_over_threshold(minutes=30):
    rows = get_flow_entries(status=None)
    out = []
    for r in rows:
        if r['current_status'] not in ('Registered', 'Waiting', 'Called for consultation'):
            continue
        waited = int((datetime.now() - datetime.fromisoformat(str(r['arrival_time']))).total_seconds() // 60)
        if waited < 0:
            waited = 0
        if waited > minutes:
            r['wait_minutes'] = waited
            out.append(r)
    return out


def get_patient_flow_dashboard(department=None):
    stats = get_patient_flow_stats()
    queues = get_department_queue(department=department)
    entries = get_flow_entries(department=department)
    alerts = get_flow_alerts(unread_only=True, limit=20)
    return {'stats': stats, 'queues': queues, 'entries': entries[:120], 'alerts': alerts}


def get_patient_flow_analytics():
    _ensure_runtime_ready()
    conn = get_db_connection()
    by_stage = conn.execute("SELECT current_status AS stage, COUNT(*) AS count FROM patient_flow_entries GROUP BY current_status ORDER BY count DESC").fetchall()
    peak = conn.execute("SELECT strftime('%H', arrival_time) AS hour, COUNT(*) AS count FROM patient_flow_entries WHERE date(arrival_time)=? GROUP BY strftime('%H', arrival_time) ORDER BY count DESC LIMIT 6", (_today(),)).fetchall()
    dep_wait = conn.execute(
        '''
        SELECT department, AVG(CAST((julianday(updated_at)-julianday(arrival_time))*24*60 AS INTEGER)) AS avg_minutes
        FROM patient_flow_entries
        GROUP BY department
        ORDER BY avg_minutes DESC
        '''
    ).fetchall()
    conn.close()
    return {
        'patient_count_by_stage': [dict(r) for r in by_stage],
        'peak_hours': [dict(r) for r in peak],
        'average_wait_by_department': [dict(r) for r in dep_wait],
        'summary': get_patient_flow_stats(),
    }


def handle_patient_flow_chat_command(message, user_role='Administrator', user_id=None):
    text = (message or '').strip()
    low = text.lower()

    if 'register' in low and ('walk-in' in low or 'new patient' in low):
        nm = re.search(r'patient\s+([a-z\s]+?)(?:\sage|\sgender|\ssymptoms|\sdepartment|$)', text, re.IGNORECASE)
        if not nm:
            return {'success': False, 'response': 'Please provide patient name. Example: Register walk-in patient Arjun age 35 gender male symptoms fever department General Medicine'}
        age = re.search(r'age\s+(\d{1,3})', text, re.IGNORECASE)
        gender = re.search(r'gender\s+([a-z]+)', text, re.IGNORECASE)
        sym = re.search(r'symptoms?\s+(.+?)(?:\sdepartment|$)', text, re.IGNORECASE)
        dep = re.search(r'department\s+([a-z\s]+)$', text, re.IGNORECASE)
        r = register_patient_entry(
            patient_name=nm.group(1).strip().title(),
            age=int(age.group(1)) if age else None,
            gender=gender.group(1).title() if gender else None,
            symptoms=sym.group(1).strip() if sym else '',
            department=dep.group(1).strip().title() if dep else None,
            entry_type='walk-in',
            actor_user_id=user_id,
            actor_role=user_role,
        )
        return {'success': r['success'], 'response': r['message']}

    if 'show current queue' in low or 'queue in' in low:
        dm = re.search(r'(?:queue in|queue for|in)\s+([a-z\s]+)$', text, re.IGNORECASE)
        dep = dm.group(1).strip().title() if dm else None
        rows = get_department_queue(dep)
        if not rows:
            return {'success': True, 'response': f'No active queue found{f" in {dep}" if dep else ""}.'}
        return {'success': True, 'response': f'Current queue{f" in {dep}" if dep else ""}:', 'data': rows[:40]}

    if 'move patient token' in low or 'move token' in low:
        tm = re.search(r'(PF\d+)', text, re.IGNORECASE)
        if not tm:
            return {'success': False, 'response': 'Please provide token like PF023.'}
        stage_map = {'consultation': 'In consultation', 'called': 'Called for consultation', 'waiting': 'Waiting', 'lab': 'Sent to lab', 'pharmacy': 'Sent to pharmacy', 'admitted': 'Admitted', 'discharged': 'Discharged', 'completed': 'Completed / exited'}
        target = None
        for k, v in stage_map.items():
            if k in low:
                target = v
                break
        if not target:
            return {'success': False, 'response': 'Please specify target stage. Example: Move token PF023 to consultation'}
        r = transition_patient_stage(tm.group(1).upper(), target, actor_user_id=user_id, actor_role=user_role, action_source='chatbot', notes='Updated by chatbot')
        return {'success': r['success'], 'response': r['message']}

    if 'send patient' in low and 'to lab' in low:
        pm = re.search(r'send patient\s+([a-z\s]+?)\s+to lab', text, re.IGNORECASE)
        if not pm:
            return {'success': False, 'response': 'Please provide patient name. Example: Send patient Arjun to lab'}
        e = find_patient_flow(pm.group(1).strip())
        if not e:
            return {'success': False, 'response': 'Patient not found in flow.'}
        r = transition_patient_stage(e['token'], 'Sent to lab', actor_user_id=user_id, actor_role=user_role, action_source='chatbot', notes='Sent to lab by chatbot')
        return {'success': r['success'], 'response': r['message']}

    if 'where is patient' in low or 'current location' in low:
        pm = re.search(r'(?:where is patient|where is|location of)\s+([a-z0-9\s]+)', text, re.IGNORECASE)
        if not pm:
            return {'success': False, 'response': 'Please provide patient name or token.'}
        e = find_patient_flow(pm.group(1).strip())
        if not e:
            return {'success': False, 'response': 'Patient not found in patient flow.'}
        return {'success': True, 'response': f"{e['patient_name']} is currently at {e['current_location']} ({e['current_status']}).", 'data': [e]}

    if 'waiting more than' in low:
        mm = re.search(r'waiting more than\s+(\d+)', low)
        threshold = int(mm.group(1)) if mm else 30
        rows = get_waiting_over_threshold(threshold)
        if not rows:
            return {'success': True, 'response': f'No patients waiting more than {threshold} minutes.'}
        return {'success': True, 'response': f'Patients waiting more than {threshold} minutes:', 'data': rows[:40]}

    if 'allocate bed' in low:
        q = re.search(r'(PF\d+)', text, re.IGNORECASE)
        e = find_patient_flow(q.group(1).upper() if q else text)
        if not e:
            return {'success': False, 'response': 'Patient/token not found for bed allocation.'}
        ai = allocate_bed_ai(e.get('patient_id'), 'critical' if e.get('emergency_flag') else 'normal')
        if not ai.get('success'):
            return {'success': False, 'response': ai.get('message', 'No bed available')}
        out = allocate_bed(ai['bed_id'], e.get('patient_id'), _today(), ai_triggered=True)
        return {'success': out.get('success', False), 'response': out.get('message', 'Unable to allocate bed.')}

    if 'discharge patient' in low:
        e = None
        q = re.search(r'(PF\d+)', text, re.IGNORECASE)
        if q:
            e = find_patient_flow(q.group(1).upper())
        if not e:
            pm = re.search(r'discharge patient\s+([a-z\s]+)', text, re.IGNORECASE)
            if pm:
                e = find_patient_flow(pm.group(1).strip())
        if not e:
            return {'success': False, 'response': 'Patient not found for discharge.'}
        conn = get_db_connection()
        bed = conn.execute("SELECT b.id AS bed_id FROM bed_allocations ba JOIN beds b ON b.id=ba.bed_id WHERE ba.patient_flow_entry_id=? AND ba.status='active' ORDER BY ba.id DESC LIMIT 1", (e['id'],)).fetchone()
        conn.close()
        if bed:
            out = discharge_patient(bed['bed_id'])
        else:
            out = transition_patient_stage(e['token'], 'Discharged', actor_user_id=user_id, actor_role=user_role, action_source='chatbot', notes='Discharged by chatbot')
        return {'success': out.get('success', False), 'response': out.get('message', 'Unable to discharge patient.')}

    if 'summary' in low or 'bottleneck' in low:
        s = get_patient_flow_stats()
        return {'success': True, 'response': f"Today's patient flow: total={s['today_entries']}, queue={s['active_queue_count']}, emergency={s['emergency_patients']}, consultation={s['in_consultation']}, lab={s['in_lab']}, admitted={s['admitted']}, discharged={s['discharged']}, avg wait={s['average_wait_minutes']} min.", 'data': [{'metric': k, 'value': v} for k, v in s.items() if isinstance(v, (int, float))]}

    if 'next step' in low:
        tm = re.search(r'(PF\d+)', text, re.IGNORECASE)
        if not tm:
            return {'success': False, 'response': 'Please provide token. Example: What is next step for PF011'}
        e = find_patient_flow(tm.group(1).upper())
        if not e:
            return {'success': False, 'response': 'Token not found.'}
        return {'success': True, 'response': f"Next step for {e['token']}: stage is {e['current_status']}. Move according to flow policy."}

    return {'success': True, 'response': 'I can register patients, show queue, move flow stages, send patients to lab, allocate beds, discharge, and show summary.'}

def request_consultation(db, record, patient, doctor, department, item=None):
    from agents.appointment_policy import enqueue
    if not db.execute("SELECT 1 FROM patient_flow_entries WHERE id=? AND patient_id=? AND current_status='Admitted'",
                      (record,patient)).fetchone():
        raise PermissionError
    return enqueue(db,f"inpatient:{record}:{department}","inpatient",
                   dict(record=record,patient=patient,doctor=doctor,department=department,item=item),"Patient Flow")


def appointment_receipt(db,record,reference,at):
    db.execute("""INSERT INTO flow_alerts(alert_type,severity,title,message,department,token,patient_flow_entry_id,created_at)
        SELECT 'consultation','Normal','Ward consultation scheduled',?,department,token,id,?
        FROM patient_flow_entries WHERE id=?""",(reference,at,record))
