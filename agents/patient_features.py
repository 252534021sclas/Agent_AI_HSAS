import json
import re
from datetime import datetime

from database.db_setup import get_db_connection
from services.notification_service import create_notification_record


EMERGENCY_KEYWORDS = [
    'chest pain', 'breathing difficulty', 'shortness of breath',
    'severe bleeding', 'stroke', 'unconscious', 'accident', 'trauma',
    'seizure', 'heart attack',
]

HIGH_KEYWORDS = ['high fever', 'fainting', 'vomiting blood', 'severe pain', 'sudden weakness']
MEDIUM_KEYWORDS = ['fever', 'persistent cough', 'dizziness', 'migraine', 'back pain', 'infection', 'allergy']

SYMPTOM_DEPARTMENT_RULES = {
    'cardiology': ['chest', 'palpitation', 'heart', 'bp', 'pressure'],
    'neurology': ['headache', 'migraine', 'seizure', 'stroke', 'dizziness'],
    'orthopedics': ['joint', 'bone', 'fracture', 'back', 'knee'],
    'pediatrics': ['child', 'infant', 'vaccination', 'pediatric'],
    'dermatology': ['skin', 'rash', 'itching', 'acne'],
    'ent': ['ear', 'nose', 'throat', 'sinus'],
    'general medicine': ['fever', 'cold', 'cough', 'weakness', 'fatigue'],
    'gynecology': ['pregnancy', 'period', 'menstrual', 'pelvic'],
    'oncology': ['tumor', 'cancer', 'chemotherapy'],
    'urology': ['urine', 'urinary', 'bladder', 'prostate'],
    'nephrology': ['kidney', 'creatinine', 'dialysis'],
    'pulmonology': ['breath', 'asthma', 'lung', 'respiratory'],
    'psychiatry': ['anxiety', 'depression', 'panic', 'stress'],
    'ophthalmology': ['eye', 'vision', 'blurred'],
    'gastroenterology': ['stomach', 'gastric', 'liver', 'abdomen', 'digestion'],
    'emergency': ['accident', 'trauma', 'unconscious', 'stroke'],
}

DEPARTMENT_SYNONYMS = {
    'cardiology': ['cardiology', 'cardiologist', 'cardio', 'heart doctor'],
    'neurology': ['neurology', 'neurologist'],
    'orthopedics': ['orthopedics', 'orthopedic', 'bone doctor', 'joint doctor'],
    'pediatrics': ['pediatrics', 'pediatric', 'child doctor', 'kids doctor'],
    'dermatology': ['dermatology', 'dermatologist', 'skin doctor'],
    'ent': ['ent', 'ear nose throat', 'throat doctor', 'sinus doctor'],
    'general medicine': ['general medicine', 'general physician', 'physician', 'fever doctor'],
    'gynecology': ['gynecology', 'gynaecology', 'gynecologist', 'women health'],
    'pulmonology': ['pulmonology', 'pulmonologist', 'lung doctor', 'respiratory doctor'],
    'oncology': ['oncology', 'oncologist', 'cancer doctor'],
    'urology': ['urology', 'urologist'],
    'psychiatry': ['psychiatry', 'psychiatrist', 'mental health'],
    'nephrology': ['nephrology', 'nephrologist', 'kidney doctor'],
    'ophthalmology': ['ophthalmology', 'ophthalmologist', 'eye doctor'],
    'gastroenterology': ['gastroenterology', 'gastroenterologist', 'stomach doctor'],
    'emergency': ['emergency', 'er'],
}


def normalize_department_text(value):
    text = (value or '').strip().lower()
    if not text:
        return None
    for canonical, aliases in DEPARTMENT_SYNONYMS.items():
        if text == canonical or text in aliases or any(alias in text for alias in aliases):
            return canonical
    return text


def _selected_family_member(conn, session):
    family_member_id = session.get('selected_family_member_id')
    if not family_member_id:
        return None
    return conn.execute(
        'SELECT * FROM family_members WHERE id = ? AND patient_user_id = ?',
        (family_member_id, session.get('user_id')),
    ).fetchone()


def get_active_patient_context(session):
    conn = get_db_connection()
    patient = conn.execute('SELECT * FROM patients WHERE user_id = ?', (session.get('user_id'),)).fetchone()
    family_member = _selected_family_member(conn, session)
    conn.close()
    return patient, family_member


def create_notification(patient_id, category, title, message, family_member_id=None):
    conn = get_db_connection()
    patient = conn.execute('SELECT user_id FROM patients WHERE id = ?', (patient_id,)).fetchone()
    conn.close()
    create_notification_record(
        patient_id=patient_id,
        user_id=(patient['user_id'] if patient else None),
        audience_role='Patient',
        family_member_id=family_member_id,
        category=category,
        title=title,
        message=message,
    )


def analyze_symptoms(patient_id, symptoms_text, analysis_source='dashboard', family_member_id=None):
    text = (symptoms_text or '').lower().strip()
    emergency = any(keyword in text for keyword in EMERGENCY_KEYWORDS)
    if emergency:
        severity = 'high'
        suggested_department = 'Emergency'
        action = 'Emergency mode activated. Please seek immediate emergency care or call hospital emergency desk now.'
    else:
        severity = 'low'
        if any(k in text for k in HIGH_KEYWORDS):
            severity = 'high'
        elif any(k in text for k in MEDIUM_KEYWORDS):
            severity = 'medium'

        suggested_department = 'General Medicine'
        for dept, keywords in SYMPTOM_DEPARTMENT_RULES.items():
            if any(k in text for k in keywords):
                suggested_department = dept.title()
                break
        action = 'Book an appointment in the suggested department for doctor consultation.'
        if severity == 'high':
            action = 'Prioritize urgent consultation today. If symptoms worsen, switch to emergency care.'

    conn = get_db_connection()
    department = conn.execute('SELECT id, name FROM departments WHERE lower(name) = ?', (suggested_department.lower(),)).fetchone()
    doctors = conn.execute(
        '''
        SELECT id, full_name, specialization, schedule, availability_status
        FROM doctors
        WHERE department_id = ?
        ORDER BY availability_status DESC, full_name
        LIMIT 6
        ''',
        (department['id'],),
    ).fetchall() if department else []

    conn.execute(
        '''
        INSERT INTO symptom_analysis_history(
            patient_id, family_member_id, symptoms_text, severity, suggested_department_id, suggested_department,
            suggested_action, emergency_flag, analysis_source, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        (
            patient_id,
            family_member_id,
            symptoms_text,
            severity,
            department['id'] if department else None,
            department['name'] if department else suggested_department,
            action,
            1 if emergency else 0,
            analysis_source,
            datetime.now().isoformat(sep=' '),
        ),
    )
    conn.commit()
    conn.close()

    return {
        'severity': severity,
        'emergency': emergency,
        'suggested_department': department['name'] if department else suggested_department,
        'suggested_action': action,
        'suggested_doctors': [dict(d) for d in doctors],
    }


def get_notifications(patient_id, family_member_id=None, unread_only=False):
    conn = get_db_connection()
    params = [patient_id]
    where = 'patient_id = ?'
    if family_member_id:
        where += ' AND (family_member_id = ? OR family_member_id IS NULL)'
        params.append(family_member_id)
    if unread_only:
        where += ' AND is_read = 0'
    rows = conn.execute(
        f'''
        SELECT id, category, title, message, is_read, created_at
        FROM notifications
        WHERE {where} AND audience_role = 'Patient'
        ORDER BY created_at DESC
        LIMIT 100
        ''',
        params,
    ).fetchall()
    unread_count = conn.execute(
        f'''
        SELECT COUNT(*) FROM notifications
        WHERE {where.replace('LIMIT 100', '')} AND audience_role = 'Patient' AND is_read = 0
        ''',
        params,
    ).fetchone()[0]
    conn.close()
    return [dict(r) for r in rows], unread_count


def mark_notification_read(patient_id, notification_id):
    conn = get_db_connection()
    conn.execute(
        "UPDATE notifications SET is_read = 1 WHERE id = ? AND patient_id = ? AND audience_role = 'Patient'",
        (notification_id, patient_id),
    )
    conn.commit()
    conn.close()


def mark_all_notifications_read(patient_id):
    conn = get_db_connection()
    conn.execute("UPDATE notifications SET is_read = 1 WHERE patient_id = ? AND audience_role = 'Patient'", (patient_id,))
    conn.commit()
    conn.close()


def get_patient_summary(patient_id, family_member_id=None):
    conn = get_db_connection()
    target_family_clause = 'AND (family_member_id = ? OR family_member_id IS NULL)' if family_member_id else 'AND family_member_id IS NULL'
    family_params = [family_member_id] if family_member_id else []

    appointments = conn.execute(
        '''
        SELECT id, doctor_name, department, appointment_date, appointment_time, status
        FROM appointments
        WHERE patient_id = ?
        ORDER BY appointment_date DESC, appointment_time DESC
        LIMIT 10
        ''',
        (patient_id,),
    ).fetchall()
    prescriptions = conn.execute(
        f'''
        SELECT id, medicine_name, dosage, schedule, duration_days, instructions, refill_required, status, start_date, end_date
        FROM prescriptions
        WHERE patient_id = ? {target_family_clause}
        ORDER BY created_at DESC
        LIMIT 10
        ''',
        [patient_id, *family_params],
    ).fetchall()
    records = conn.execute(
        f'''
        SELECT mr.id, mr.record_date, mr.diagnosis, mr.doctor_notes, d.full_name AS doctor_name, dep.name AS department_name
        FROM medical_records mr
        LEFT JOIN doctors d ON d.id = mr.doctor_id
        LEFT JOIN departments dep ON dep.id = mr.department_id
        WHERE mr.patient_id = ? {target_family_clause}
        ORDER BY mr.record_date DESC
        LIMIT 15
        ''',
        [patient_id, *family_params],
    ).fetchall()
    labs = conn.execute(
        '''
        SELECT id, title AS test_type, report_date AS test_date, status, report_type AS flags, summary AS result_summary
        FROM reports
        WHERE patient_id = ?
        ORDER BY report_date DESC, id DESC
        LIMIT 10
        ''',
        (patient_id,),
    ).fetchall()
    alerts = conn.execute(
        f'''
        SELECT id, alert_type, alert_message, severity, created_at
        FROM predictive_alerts
        WHERE patient_id = ? {target_family_clause} AND is_active = 1
        ORDER BY created_at DESC
        LIMIT 10
        ''',
        [patient_id, *family_params],
    ).fetchall()
    notif_rows = conn.execute(
        '''
        SELECT id, category, title, message, is_read, created_at
        FROM notifications
        WHERE patient_id = ? AND audience_role = 'Patient'
        ORDER BY created_at DESC
        LIMIT 10
        ''',
        (patient_id,),
    ).fetchall()
    conn.close()

    recommendations = build_recommendations(patient_id, family_member_id=family_member_id)

    return {
        'upcoming_appointments': [dict(a) for a in appointments if a['appointment_date'] >= datetime.now().date().isoformat()][:5],
        'recent_consultations': [dict(a) for a in appointments][:5],
        'prescriptions': [dict(p) for p in prescriptions],
        'lab_reports': [dict(l) for l in labs],
        'medical_records': [dict(r) for r in records],
        'pending_bill_total': 0,
        'notifications': [dict(n) for n in notif_rows],
        'predictive_alerts': [dict(a) for a in alerts],
        'health_recommendations': recommendations,
    }


def build_recommendations(patient_id, family_member_id=None):
    conn = get_db_connection()
    patient = conn.execute('SELECT age, blood_group, status FROM patients WHERE id = ?', (patient_id,)).fetchone()
    recent_tests = conn.execute(
        '''
        SELECT status, flags, test_type
        FROM lab_tests
        WHERE patient_id = ?
        ORDER BY test_date DESC
        LIMIT 6
        ''',
        (patient_id,),
    ).fetchall()
    recent_appts = conn.execute(
        '''
        SELECT appointment_date, status
        FROM appointments
        WHERE patient_id = ?
        ORDER BY appointment_date DESC
        LIMIT 6
        ''',
        (patient_id,),
    ).fetchall()
    active_meds = conn.execute(
        '''
        SELECT medicine_name, refill_required
        FROM prescriptions
        WHERE patient_id = ? AND status = 'active'
        LIMIT 6
        ''',
        (patient_id,),
    ).fetchall()
    conn.close()

    recommendations = []
    if patient and patient['age'] >= 45:
        recommendations.append('Schedule routine blood pressure and cardiac wellness checkups every 6 months.')
    if any(t['flags'] == 'Abnormal' or t['status'] == 'Critical' for t in recent_tests):
        recommendations.append('Recent reports show abnormal trends. Please book a doctor follow-up soon.')
    if any(a['status'] in ('Cancelled', 'No-Show') for a in recent_appts[:3]):
        recommendations.append('You missed recent consultations. Consider rebooking to maintain continuity of care.')
    if any(m['refill_required'] == 1 for m in active_meds):
        recommendations.append('One or more active medicines may need refill. Review your prescription tracker.')
    if not recommendations:
        recommendations.append('Maintain hydration, balanced diet, and periodic preventive checkups.')
    recommendations.append('These are supportive recommendations and not a confirmed diagnosis.')
    return recommendations


def get_family_members(patient_user_id):
    conn = get_db_connection()
    rows = conn.execute(
        '''
        SELECT id, relation, full_name, age, gender, blood_group, phone, created_at
        FROM family_members
        WHERE patient_user_id = ?
        ORDER BY created_at DESC
        ''',
        (patient_user_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def add_family_member(patient_user_id, relation, full_name, age, gender, blood_group, phone):
    conn = get_db_connection()
    conn.execute(
        '''
        INSERT INTO family_members(patient_user_id, relation, full_name, age, gender, blood_group, phone, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        (patient_user_id, relation, full_name, age, gender, blood_group, phone, datetime.now().isoformat(sep=' ')),
    )
    conn.commit()
    conn.close()


def update_family_member(patient_user_id, family_member_id, relation, full_name, age, gender, blood_group, phone):
    conn = get_db_connection()
    conn.execute(
        '''
        UPDATE family_members
        SET relation = ?, full_name = ?, age = ?, gender = ?, blood_group = ?, phone = ?
        WHERE id = ? AND patient_user_id = ?
        ''',
        (relation, full_name, age, gender, blood_group, phone, family_member_id, patient_user_id),
    )
    conn.commit()
    conn.close()


def get_predictive_alerts(patient_id, family_member_id=None):
    conn = get_db_connection()
    if family_member_id:
        rows = conn.execute(
            '''
            SELECT id, alert_type, alert_message, severity, created_at
            FROM predictive_alerts
            WHERE patient_id = ? AND is_active = 1 AND (family_member_id = ? OR family_member_id IS NULL)
            ORDER BY created_at DESC
            ''',
            (patient_id, family_member_id),
        ).fetchall()
    else:
        rows = conn.execute(
            '''
            SELECT id, alert_type, alert_message, severity, created_at
            FROM predictive_alerts
            WHERE patient_id = ? AND is_active = 1 AND family_member_id IS NULL
            ORDER BY created_at DESC
            ''',
            (patient_id,),
        ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def trigger_emergency_event(patient_id, trigger_text, family_member_id=None):
    guidance = (
        'Emergency mode activated. Call local emergency services immediately, proceed to nearest ER, '
        'and avoid delaying urgent care.'
    )
    conn = get_db_connection()
    conn.execute(
        '''
        INSERT INTO emergency_events(patient_id, family_member_id, trigger_text, severity, guidance, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ''',
        (patient_id, family_member_id, trigger_text, 'high', guidance, datetime.now().isoformat(sep=' ')),
    )
    conn.commit()
    conn.close()
    create_notification(patient_id, 'emergency', 'Emergency alert triggered', guidance, family_member_id=family_member_id)
    return guidance


def get_chat_state(patient_user_id):
    conn = get_db_connection()
    row = conn.execute(
        'SELECT active_agent, context_json FROM patient_chat_state WHERE patient_user_id = ?',
        (patient_user_id,),
    ).fetchone()
    conn.close()
    if not row:
        return {'active_agent': None, 'context': {}}
    context = {}
    if row['context_json']:
        try:
            context = json.loads(row['context_json'])
        except json.JSONDecodeError:
            context = {}
    return {'active_agent': row['active_agent'], 'context': context}


def set_chat_state(patient_user_id, active_agent, context):
    conn = get_db_connection()
    conn.execute(
        '''
        INSERT INTO patient_chat_state(patient_user_id, active_agent, context_json, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(patient_user_id) DO UPDATE SET
            active_agent = excluded.active_agent,
            context_json = excluded.context_json,
            updated_at = excluded.updated_at
        ''',
        (patient_user_id, active_agent, json.dumps(context), datetime.now().isoformat(sep=' ')),
    )
    conn.commit()
    conn.close()


def detect_intent_agent(message):
    lower = message.lower()
    if any(k in lower for k in EMERGENCY_KEYWORDS):
        return 'emergency'
    if any(k in lower for k in ['symptom', 'fever', 'pain', 'cough', 'triage']):
        return 'triage'
    if any(k in lower for k in ['book', 'reschedule', 'cancel', 'slot', 'appointment']):
        return 'appointment'
    if any(k in lower for k in ['record', 'ehr', 'history', 'consultation', 'lab report']):
        return 'medical_records'
    if any(k in lower for k in ['medicine', 'prescription', 'tablet', 'dose', 'refill']):
        return 'medication'
    if any(k in lower for k in ['recommend', 'advice', 'wellness', 'follow-up']):
        return 'recommendation'
    if any(k in lower for k in ['notification', 'alert', 'update']):
        return 'notifications'
    if any(k in lower for k in ['family', 'mother', 'father', 'child']):
        return 'family'
    return 'dashboard'


def parse_family_target(message):
    lower = message.lower()
    relation_map = ['mother', 'father', 'child', 'son', 'daughter', 'wife', 'husband']
    for rel in relation_map:
        if re.search(rf'\b{rel}\b', lower):
            return rel.title()
    return None


def normalize_slot_datetime(date_str, time_str):
    date_value = str(date_str).strip().split('T')[0]
    time_value = str(time_str).strip().lower()
    time_value = time_value.replace('.', ':')
    if re.match(r'^\d{1,2}$', time_value):
        time_value = f'{int(time_value):02d}:00'
    if re.match(r'^\d{1,2}:\d{2}\s*(am|pm)$', time_value):
        dt = datetime.strptime(time_value.replace(' ', ''), '%I:%M%p')
        time_value = dt.strftime('%H:%M')
    elif re.match(r'^\d{1,2}\s*(am|pm)$', time_value):
        dt = datetime.strptime(time_value.replace(' ', ''), '%I%p')
        time_value = dt.strftime('%H:%M')
    elif re.match(r'^\d{1,2}:\d{2}$', time_value):
        hh, mm = time_value.split(':')
        time_value = f'{int(hh):02d}:{mm}'
    else:
        raise ValueError('Invalid time format')
    return date_value, time_value


def parse_datetime_preferences(message):
    lower = message.lower()
    date_pref = None
    time_pref = None
    part_of_day = None

    if 'tomorrow' in lower:
        date_pref = datetime.now().date().fromordinal(datetime.now().date().toordinal() + 1).isoformat()
    else:
        date_match = re.search(r'\b(20\d{2}-\d{2}-\d{2})\b', lower)
        if date_match:
            date_pref = date_match.group(1)

    time_match = re.search(r'\b(\d{1,2}(:\d{2})?\s*(am|pm)?)\b', lower)
    if time_match:
        token = time_match.group(1)
        if any(c.isdigit() for c in token):
            try:
                _, time_pref = normalize_slot_datetime(date_pref or datetime.now().date().isoformat(), token)
            except Exception:
                time_pref = None

    if 'morning' in lower:
        part_of_day = 'morning'
    elif 'afternoon' in lower:
        part_of_day = 'afternoon'
    elif 'evening' in lower or 'night' in lower:
        part_of_day = 'evening'

    return {'date': date_pref, 'time': time_pref, 'part_of_day': part_of_day}


def _part_of_day_match(time_24h, part_of_day):
    hour = int(time_24h.split(':')[0])
    if part_of_day == 'morning':
        return 8 <= hour <= 11
    if part_of_day == 'afternoon':
        return 12 <= hour <= 16
    if part_of_day == 'evening':
        return 17 <= hour <= 21
    return True


def _map_symptom_to_department(symptom_text):
    text = (symptom_text or '').lower()
    for department, tokens in SYMPTOM_DEPARTMENT_RULES.items():
        if any(t in text for t in tokens):
            return normalize_department_text(department)
    return None


def get_available_slots_for_doctor(doctor_id, date_iso):
    from agents.appointment_agent import find_available_slots
    return find_available_slots(doctor_id, date_iso)


def validate_slot_is_available(doctor_id, date_iso, time_24h):
    conn = get_db_connection()
    row = conn.execute(
        '''
        SELECT 1
        FROM appointments
        WHERE doctor_id = ? AND appointment_date = ? AND appointment_time = ?
          AND status NOT IN ('Cancelled', 'No-Show')
        ''',
        (doctor_id, date_iso, time_24h),
    ).fetchone()
    conn.close()
    return row is None


def reserve_or_book_slot(patient_id, doctor_id, date_iso, time_24h, patient_name=None, user_id=None):
    from agents.appointment_agent import create_appointment
    return create_appointment(
        patient_id,
        doctor_id,
        date_iso,
        time_24h,
        patient_name=patient_name,
        user_id=user_id,
    )


def _build_slot_objects(doctor_row, date_iso, slots):
    return [
        {
            'doctor_id': doctor_row['id'],
            'doctor_name': doctor_row['full_name'],
            'slot_date': date_iso,
            'slot_time': slot,
            'slot_datetime': f'{date_iso}T{slot}:00',
            'display_text': f"{doctor_row['full_name']} on {date_iso} at {slot}",
        }
        for slot in slots
    ]


def get_available_doctors_for_datetime(date_iso, time_24h=None, filters=None):
    filters = filters or {}
    requested_department = normalize_department_text(filters.get('department'))
    requested_specialization = (filters.get('specialization') or '').strip().lower() or None
    conn = get_db_connection()
    params = []
    where = ['1 = 1']
    if requested_department:
        where.append('lower(d.department) LIKE ?')
        params.append(f"%{requested_department}%")
    if requested_specialization:
        where.append('lower(d.specialization) LIKE ?')
        params.append(f"%{requested_specialization}%")
    if filters.get('doctor_name'):
        where.append('lower(d.full_name) LIKE ?')
        params.append(f"%{filters['doctor_name'].lower()}%")
    if filters.get('symptoms'):
        mapped_department = _map_symptom_to_department(filters['symptoms'])
        if mapped_department:
            where.append('lower(d.department) LIKE ?')
            params.append(f'%{normalize_department_text(mapped_department)}%')

    doctors = conn.execute(
        f'''
        SELECT d.id, d.full_name, d.department, d.specialization, d.schedule, d.availability_status, d.shift_start, d.shift_end
        FROM doctors d
        WHERE {' AND '.join(where)}
        ORDER BY d.availability_status DESC, d.full_name
        LIMIT 40
        ''',
        params,
    ).fetchall()
    conn.close()

    target_date = date_iso
    exact_matches = []
    nearest_matches = []
    date_candidates = [date_iso]
    if not filters.get('date_explicit'):
        base = datetime.fromisoformat(date_iso).date()
        date_candidates = [(base.fromordinal(base.toordinal() + offset)).isoformat() for offset in range(0, 6)]
    for candidate_date in date_candidates:
        exact_matches = []
        nearest_matches = []
        for doctor in doctors:
            slots = get_available_slots_for_doctor(doctor['id'], candidate_date)
            doctor_payload = dict(doctor)
            doctor_payload['shift'] = f"{doctor['shift_start']}-{doctor['shift_end']}"
            if time_24h and time_24h in slots:
                exact_matches.append({'doctor': doctor_payload, 'slots': _build_slot_objects(doctor, candidate_date, [time_24h])})
            else:
                filtered_slots = slots
                part_of_day = filters.get('part_of_day')
                if part_of_day:
                    filtered_slots = [s for s in slots if _part_of_day_match(s, part_of_day)]
                if filtered_slots:
                    nearest_matches.append({'doctor': doctor_payload, 'slots': _build_slot_objects(doctor, candidate_date, filtered_slots[:4])})
        if exact_matches or nearest_matches:
            target_date = candidate_date
            break

    return exact_matches, nearest_matches, target_date


def match_selected_slot(user_input, stored_slots):
    if not stored_slots:
        return None
    msg = user_input.lower().strip()
    ordinal_map = {'first': 0, '1st': 0, 'second': 1, '2nd': 1, 'third': 2, '3rd': 2}
    for key, idx in ordinal_map.items():
        if key in msg and idx < len(stored_slots):
            return stored_slots[idx]
    if msg in ('book this', 'book it', 'confirm', 'yes', 'go ahead'):
        return stored_slots[0]

    for slot in stored_slots:
        text = f"{slot['doctor_name']} {slot['slot_date']} {slot['slot_time']}".lower()
        if slot['slot_time'].lower() in msg:
            if slot['slot_date'] in msg or 'tomorrow' in msg or 'today' in msg:
                return slot
            if len(stored_slots) == 1:
                return slot
        if slot['doctor_name'].lower() in msg and slot['slot_time'].lower() in msg:
            return slot
        if text in msg:
            return slot
    return None
