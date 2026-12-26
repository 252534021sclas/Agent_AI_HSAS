from services.lab_service import (
    create_lab_request,
    enter_lab_result,
    get_lab_queue_summary,
    list_lab_requests,
    update_lab_request_status,
)


def _map_request_to_legacy(row):
    workflow = row.get('workflow_status')
    status = 'Processing'
    if workflow in ('Report Ready', 'Delivered'):
        status = 'Completed'
    return {
        'id': row['id'],
        'patient_id': row['patient_id'],
        'patient_name': row['patient_name'],
        'doctor_name': row.get('doctor_name'),
        'test_type': row['test_type'],
        'test_date': row['requested_date'],
        'status': status,
        'flags': 'Abnormal' if row['priority'] == 'Urgent' else 'Normal',
        'ai_analysis': f"Workflow: {workflow}",
        'confidence': 92,
        'report_content': '',
        'test_id': row.get('test_id'),
        'sample_status': row.get('sample_status'),
        'processing_status': row.get('processing_status'),
        'result_status': row.get('result_status'),
        'priority': row.get('priority'),
        'workflow_status': workflow,
        'report_id': row.get('report_id'),
    }


def get_all_lab_tests(role=None, user_id=None):
    rows = list_lab_requests(role=role, user_id=user_id, filter_key='all')
    return [_map_request_to_legacy(r) for r in rows]


def get_diagnostic_stats(role=None, user_id=None):
    s = get_lab_queue_summary(role=role, user_id=user_id)
    return {
        'total_tests': s['total_requests'],
        'completed': s['ready'] + s['delivered'],
        'processing': s['pending'] + s['processing'],
        'critical': s['urgent'],
    }


def add_lab_test(patient_id, test_type, doctor_id=None):
    return create_lab_request(
        patient_id=patient_id,
        test_type=test_type,
        doctor_id=doctor_id,
        requested_by_role='Doctor',
        priority='Normal',
    )


def upload_test_report(test_id, report_content, is_critical=False):
    return enter_lab_result(
        request_id=test_id,
        report_content=report_content,
        remarks='Critical review recommended.' if is_critical else 'Result finalized from diagnostics upload.',
        updated_by_role='Lab',
    )


def update_test_status(test_id, status, flags, ai_analysis, confidence):
    status_map = {
        'Requested': 'Requested',
        'Sample Collected': 'Sample Collected',
        'In Processing': 'In Processing',
        'Report Ready': 'Report Ready',
        'Delivered': 'Delivered',
        'Completed': 'Report Ready',
        'Processing': 'In Processing',
    }
    target = status_map.get(status, status)
    result = update_lab_request_status(
        request_id=test_id,
        target_status=target,
        updated_by_role='Lab',
        note=ai_analysis or f'Manual update with flags {flags}',
    )
    return result


def generate_report(test_id):
    rows = list_lab_requests(filter_key='all')
    row = next((r for r in rows if r['id'] == test_id), None)
    if not row:
        return None
    return {
        'patient_name': row['patient_name'],
        'test_type': row['test_type'],
        'test_date': row['requested_date'],
        'status': row['workflow_status'],
        'flags': 'Abnormal' if row['priority'] == 'Urgent' else 'Normal',
        'ai_analysis': f"Workflow status: {row['workflow_status']}",
        'confidence': 93,
        'report_content': 'Report can be viewed from report section when ready.',
    }


def get_pending_tests(role=None, user_id=None):
    rows = list_lab_requests(role=role, user_id=user_id, filter_key='pending')
    return [_map_request_to_legacy(r) for r in rows]


def get_critical_results(role=None, user_id=None):
    rows = [r for r in list_lab_requests(role=role, user_id=user_id, filter_key='urgent') if r['workflow_status'] != 'Delivered']
    return [_map_request_to_legacy(r) for r in rows]

def review_authorized(db, record, patient, doctor):
    return db.execute("""SELECT 1 FROM lab_test_requests t JOIN lab_reports r ON r.lab_test_request_id=t.id
        WHERE t.id=? AND t.patient_id=? AND t.doctor_id=? AND lower(t.result_status) IN ('ready','delivered')
        AND lower(r.report_status) IN ('ready','delivered')""",(record,patient,doctor)).fetchone() is not None


def request_review(db, record, patient, doctor, department):
    from agents.appointment_policy import enqueue
    if not review_authorized(db,record,patient,doctor):
        raise PermissionError
    return enqueue(db,f"diagnostic:{record}","diagnostic",
                   dict(record=record,patient=patient,doctor=doctor,department=department),"Diagnostic")
