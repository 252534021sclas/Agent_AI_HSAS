import os

from database.db_setup import get_db_connection


def get_patient_reports(patient_id, report_type=None):
    conn = get_db_connection()
    params = [patient_id]
    where = 'r.patient_id = ?'
    if report_type:
        where += ' AND (lower(COALESCE(r.report_type, r.department, "")) LIKE ? OR lower(COALESCE(r.report_title, r.title, "")) LIKE ?)'
        params.append(f'%{report_type.lower()}%')
        params.append(f'%{report_type.lower()}%')
    rows = conn.execute(
        f'''
        SELECT
            r.id, r.lab_test_request_id, r.patient_id, r.doctor_id, r.appointment_id,
            COALESCE(r.report_title, r.title) AS report_title,
            COALESCE(r.department, r.report_type) AS department,
            r.title, r.report_type, r.diagnosis, r.symptoms, r.medical_history, r.prescription, r.lab_results, r.doctor_notes,
            r.summary, r.detailed_content,
            r.file_path, r.report_date, r.status, r.created_at, r.updated_at,
            d.full_name AS doctor_name, d.specialization AS doctor_specialization,
            p.full_name AS patient_name, p.patient_id AS patient_code, p.date_of_birth, p.age, p.gender, p.phone, p.email,
            p.address, p.blood_group, p.allergies, p.disease_condition, p.department, p.emergency_contact_name, p.emergency_contact_phone
        FROM reports r
        LEFT JOIN doctors d ON d.id = r.doctor_id
        LEFT JOIN patients p ON p.id = r.patient_id
        WHERE {where}
        ORDER BY r.report_date DESC, r.id DESC
        ''',
        params,
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_report_by_id(report_id):
    conn = get_db_connection()
    row = conn.execute(
        '''
        SELECT
            r.id, r.lab_test_request_id, r.patient_id, r.doctor_id, r.appointment_id,
            COALESCE(r.report_title, r.title) AS report_title,
            COALESCE(r.department, r.report_type) AS department,
            r.title, r.report_type, r.diagnosis, r.symptoms, r.medical_history, r.prescription, r.lab_results, r.doctor_notes,
            r.summary, r.detailed_content,
            r.file_path, r.report_date, r.status, r.created_at, r.updated_at,
            d.full_name AS doctor_name, d.specialization AS doctor_specialization, d.department AS doctor_department,
            p.full_name AS patient_name, p.patient_id AS patient_code, p.date_of_birth, p.age, p.gender, p.phone, p.email,
            p.address, p.blood_group, p.allergies, p.disease_condition, p.symptoms, p.emergency_contact_name, p.emergency_contact_phone
        FROM reports r
        LEFT JOIN doctors d ON d.id = r.doctor_id
        LEFT JOIN patients p ON p.id = r.patient_id
        WHERE r.id = ?
        ''',
        (report_id,),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def update_report_file_path(report_id, file_path):
    conn = get_db_connection()
    conn.execute(
        'UPDATE reports SET file_path = ?, updated_at = datetime("now") WHERE id = ?',
        (file_path, report_id),
    )
    conn.commit()
    conn.close()


def report_file_exists(report):
    path = (report or {}).get('file_path')
    return bool(path and os.path.exists(path))
