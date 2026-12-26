import re
import re
import json
from datetime import datetime, timedelta
from database.db_setup import get_db_connection
from services.notification_service import create_lab_ready_notifications, create_notification_record, get_role_notifications
from services.pdf_service import generate_report_pdf

FLOW=['Requested','Sample Collected','In Processing','Report Ready','Delivered']
DER={'Requested':('Pending','Pending','Pending'),'Sample Collected':('Collected','Pending','Pending'),'In Processing':('Collected','Processing','Processing'),'Report Ready':('Collected','Completed','Ready'),'Delivered':('Collected','Completed','Delivered')}

def now(): return datetime.now().isoformat(sep=' ')
def today(): return datetime.now().date().isoformat()

def _to_float(v):
    try: return float(str(v).strip())
    except Exception: return None

def _parse_range(rng):
    txt = str(rng or '').strip().lower()
    m = re.match(r'^\s*(-?\d+(?:\.\d+)?)\s*[-to]+\s*(-?\d+(?:\.\d+)?)\s*$', txt)
    if m: return float(m.group(1)), float(m.group(2))
    return None

def _severity_from_value(value, rng):
    fv = _to_float(value)
    rr = _parse_range(rng)
    if fv is None or rr is None: return 'Info', False
    lo, hi = rr
    if lo <= fv <= hi: return 'Info', False
    span = max((hi - lo), 1.0)
    if fv < lo:
        delta = (lo - fv) / span
    else:
        delta = (fv - hi) / span
    if delta >= 0.6: return 'Critical', True
    if delta >= 0.25: return 'Warning', False
    return 'Info', False

def _insight_text(param, value):
    p = (param or '').lower()
    if 'glucose' in p or 'sugar' in p: return f'{param}: elevated values may indicate diabetes risk.'
    if 'hemoglobin' in p or 'hb' in p: return f'{param}: low values may indicate anemia risk.'
    if 'creatinine' in p: return f'{param}: elevated values may indicate kidney function concern.'
    if 'cholesterol' in p or 'lipid' in p: return f'{param}: abnormal values may indicate cardiovascular risk.'
    return f'{param}: value requires clinical correlation.'

def _upsert_tat(conn, rid):
    row = fetch_req(conn, rid)
    if not row: return
    started = row['requested_date']
    ended = row['delivered_at'] or row['report_ready_at'] or row['updated_at']
    actual_min = None
    if started and ended:
        try:
            sdt = datetime.fromisoformat(str(started).replace(' ', 'T'))
            edt = datetime.fromisoformat(str(ended).replace(' ', 'T'))
            actual_min = int((edt - sdt).total_seconds() // 60)
        except Exception:
            actual_min = None
    expected_h = row['expected_tat_hours'] or 24
    breached = 1 if actual_min is not None and actual_min > (expected_h * 60) else 0
    conn.execute(
        'UPDATE lab_test_requests SET actual_tat_minutes=?, tat_breached=?, is_delayed=? WHERE id=?',
        (actual_min, breached, breached, rid),
    )

def _audit(action_type, entity_table, entity_id, old_value, new_value, actor_user_id, actor_role, source='system'):
    c = get_db_connection()
    c.execute(
        '''
        INSERT INTO lab_action_audit(action_type, entity_table, entity_id, old_value, new_value, actor_user_id, actor_role, action_source, created_at)
        VALUES(?,?,?,?,?,?,?,?,?)
        ''',
        (action_type, entity_table, str(entity_id) if entity_id is not None else None, old_value, new_value, actor_user_id, actor_role, source, now()),
    )
    c.commit(); c.close()

def _consume_inventory_for_test(request_id, test_type, actor_user_id=None, actor_role='Lab'):
    c=get_db_connection()
    mappings=[
        ('CBC','CBC Tubes',1,'Box'),
        ('Blood Sugar','Insulin Pen',0.1,'Unit'),
        ('Urine Routine','Urine Containers',1,'Box'),
        ('ECG','Portable ECG Machine',0.05,'Unit'),
        ('MRI Brain','Portable ECG Machine',0.02,'Unit'),
    ]
    consumed=[]
    for key,item_name,qty,unit in mappings:
        if key.lower() in (test_type or '').lower():
            item=c.execute('SELECT id,quantity,min_stock_level,unit FROM inventory_items WHERE lower(item_name) LIKE ? ORDER BY id LIMIT 1',(f'%{item_name.lower()}%',)).fetchone()
            if not item: continue
            new_qty=max(float(item['quantity'])-qty,0)
            c.execute('UPDATE inventory_items SET quantity=?,availability_status=CASE WHEN ?>min_stock_level THEN "In Stock" WHEN ?>0 THEN "Low Stock" ELSE "Out of Stock" END,last_updated=? WHERE id=?',(new_qty,new_qty,new_qty,today(),item['id']))
            c.execute('INSERT INTO lab_inventory_usage(lab_test_request_id,inventory_item_id,quantity_used,unit,used_by_user_id,note,created_at) VALUES(?,?,?,?,?,?,?)',(request_id,item['id'],qty,unit or item['unit'],actor_user_id,'Auto consumption from processing start',now()))
            if new_qty<=float(item['min_stock_level']):
                admins=c.execute("SELECT id FROM users WHERE role='Administrator'").fetchall()
                for a in admins:
                    create_notification_record(category='inventory',title='Low stock lab item',message=f'{item_name} stock is low after processing update.',user_id=a['id'],audience_role='Administrator',related_lab_test_request_id=request_id)
            consumed.append({'item_id':item['id'],'item_name':item_name,'quantity_used':qty,'remaining':new_qty})
    c.commit(); c.close(); return consumed

def _create_critical_alerts(conn, row, critical_items):
    if not critical_items: return
    title = 'Critical lab value detected'
    message = f"Critical findings for {row['patient_name']} ({row['test_type']}): " + ', '.join([x['parameter_name'] for x in critical_items[:3]])
    aid = f"ALT-{row['id']}-{datetime.now().strftime('%H%M%S')}"
    conn.execute(
        '''
        INSERT INTO critical_alerts(alert_id, lab_test_request_id, patient_id, doctor_id, severity, title, message, is_read, created_at)
        VALUES(?,?,?,?,?,'Critical lab value detected',?,0,?)
        ''',
        (aid, row['id'], row['patient_id'], row['doctor_id'], 'Critical', message, now()),
    )
    if row['doctor_user_id']:
        create_notification_record(category='lab_critical', title=title, message=message, patient_id=row['patient_id'], doctor_id=row['doctor_id'], user_id=row['doctor_user_id'], audience_role='Doctor', related_lab_test_request_id=row['id'], related_report_id=row['report_id'])
    admin_users = conn.execute("SELECT id FROM users WHERE role='Administrator'").fetchall()
    for a in admin_users:
        create_notification_record(category='lab_critical', title=title, message=message, patient_id=row['patient_id'], doctor_id=row['doctor_id'], user_id=a['id'], audience_role='Administrator', related_lab_test_request_id=row['id'], related_report_id=row['report_id'])

def analyze_diagnostic_insights(request_id, actor_user_id=None, actor_role='Lab'):
    conn = get_db_connection()
    row = fetch_req(conn, request_id)
    if not row: conn.close(); return {'success': False, 'message': 'Lab request not found'}
    vals = conn.execute('SELECT parameter_name, parameter_value, normal_range, unit FROM lab_test_results WHERE test_id=? ORDER BY id', (request_id,)).fetchall()
    if not vals: conn.close(); return {'success': False, 'message': 'No result values available'}
    conn.execute('DELETE FROM diagnostic_insights WHERE lab_test_request_id=?', (request_id,))
    critical_items = []
    warning_count = 0
    info_count = 0
    for v in vals:
        severity, is_critical = _severity_from_value(v['parameter_value'], v['normal_range'])
        if severity == 'Warning': warning_count += 1
        if severity == 'Info': info_count += 1
        if is_critical:
            critical_items.append({'parameter_name': v['parameter_name'], 'parameter_value': v['parameter_value']})
        txt = _insight_text(v['parameter_name'], v['parameter_value'])
        conn.execute(
            '''
            INSERT INTO diagnostic_insights(lab_test_request_id, report_id, parameter_name, parameter_value, insight_type, severity, insight_text, created_at)
            VALUES(?,?,?,?,?,?,?,?)
            ''',
            (request_id, row['report_id'], v['parameter_name'], str(v['parameter_value']), 'parameter_analysis', severity, txt, now()),
        )
    criticality = 'Critical' if critical_items else ('Warning' if warning_count else 'Info')
    ai_summary = f"Lab summary: {len(vals)} parameters analyzed. Severity level: {criticality}. "
    ai_summary += 'Critical clinical review required.' if critical_items else ('Some parameters are borderline.' if warning_count else 'Values are broadly within expected range.')
    follow_up = 'Consult treating doctor immediately.' if critical_items else ('Repeat test in 7 days and consult doctor.' if warning_count else 'Continue routine follow-up as advised.')
    conn.execute(
        'UPDATE lab_test_requests SET ai_summary=?, follow_up_recommendation=?, criticality_level=?, updated_at=? WHERE id=?',
        (ai_summary, follow_up, criticality, now(), request_id),
    )
    if row['report_id']:
        conn.execute(
            'UPDATE reports SET summary=?, doctor_notes=COALESCE(doctor_notes, ?) || ?, updated_at=? WHERE id=?',
            (ai_summary, '', f"\nFollow-up: {follow_up}", now(), row['report_id']),
        )
    _create_critical_alerts(conn, row, critical_items)
    conn.commit(); conn.close()
    _audit('INSIGHT_GENERATED', 'lab_test_requests', request_id, None, json.dumps({'criticality': criticality}), actor_user_id, actor_role, 'system')
    return {'success': True, 'criticality_level': criticality, 'ai_summary': ai_summary, 'follow_up_recommendation': follow_up}

def classify(test):
    t=(test or '').lower()
    if any(k in t for k in ('mri','x-ray','ct')): return 'Radiology','Radiology'
    if any(k in t for k in ('urine','culture','micro')): return 'Microbiology','Microbiology'
    if any(k in t for k in ('cbc','blood','hemat')): return 'Hematology','Hematology'
    if any(k in t for k in ('tsh','lft','kft','biochem')): return 'Biochemistry','Biochemistry'
    return 'Clinical Pathology','Pathology'

def fetch_req(conn,rid):
    return conn.execute('''SELECT ltr.*,p.user_id AS patient_user_id,d.user_id AS doctor_user_id,ls.full_name AS assigned_lab_staff,ls.user_id AS assigned_lab_staff_user_id FROM lab_test_requests ltr LEFT JOIN patients p ON p.id=ltr.patient_id LEFT JOIN doctors d ON d.id=ltr.doctor_id LEFT JOIN lab_staff ls ON ls.id=ltr.assigned_lab_staff_id WHERE ltr.id=?''',(rid,)).fetchone()

def has_results(conn,rid):
    return bool(conn.execute('SELECT 1 FROM lab_test_results WHERE test_id=? LIMIT 1',(rid,)).fetchone())

def append_hist(conn,rid,prev,new,user_id,role,note):
    s,p,r=DER[new]
    conn.execute('''INSERT INTO lab_status_history(lab_test_request_id,previous_status,new_status,sample_status,processing_status,result_status,updated_by_user_id,updated_by_role,note,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)''',(rid,prev,new,s,p,r,user_id,role,note,now()))

def notify(row,status):
    msg={
      'Requested':f"New test request {row['test_id']} created.",'Sample Collected':f"Sample collected for {row['test_type']}.",'In Processing':f"{row['test_type']} moved to processing.",'Report Ready':f"Your {row['test_type']} report is ready.",'Delivered':f"Your {row['test_type']} report has been delivered."
    }.get(status,f"{row['test_type']} updated to {status}.")
    title=f'Lab Update: {status}'
    if row['patient_user_id']:
        create_notification_record(category='lab',title=title,message=msg,patient_id=row['patient_id'],doctor_id=row['doctor_id'],user_id=row['patient_user_id'],audience_role='Patient',related_lab_test_request_id=row['id'],related_report_id=row['report_id'])
    if row['doctor_user_id']:
        create_notification_record(category='lab',title=title,message=f"Patient {row['patient_name']}: {msg}",patient_id=row['patient_id'],doctor_id=row['doctor_id'],user_id=row['doctor_user_id'],audience_role='Doctor',related_lab_test_request_id=row['id'],related_report_id=row['report_id'])

def resolve_lab(conn,test_type):
    lname,cat=classify(test_type)
    row=conn.execute('SELECT id,lab_name,test_category,turnaround_hours FROM labs WHERE lower(lab_name)=? LIMIT 1',(lname.lower(),)).fetchone()
    if row: return row
    row=conn.execute('SELECT id,lab_name,test_category,turnaround_hours FROM labs ORDER BY id LIMIT 1').fetchone()
    if row: return row
    conn.execute('INSERT INTO labs(lab_code,lab_name,test_category,turnaround_hours) VALUES(?,?,?,?)',('LAB-DEF',lname,cat,24))
    return conn.execute('SELECT id,lab_name,test_category,turnaround_hours FROM labs ORDER BY id DESC LIMIT 1').fetchone()

def resolve_staff(conn,lab_id,user_id=None):
    if user_id:
        r=conn.execute('SELECT id,full_name FROM lab_staff WHERE user_id=?',(user_id,)).fetchone()
        if r: return r
    r=conn.execute('SELECT id,full_name FROM lab_staff WHERE lab_id=? ORDER BY id LIMIT 1',(lab_id,)).fetchone()
    if r: return r
    return conn.execute('SELECT id,full_name FROM lab_staff ORDER BY id LIMIT 1').fetchone()

def list_lab_requests(role=None,user_id=None,filter_key='all',query=None,today_only=False,department=None,test_type=None,date_from=None,date_to=None):
    conn=get_db_connection(); where=['1=1']; params=[]
    if role=='Doctor':
        d=conn.execute('SELECT id FROM doctors WHERE user_id=?',(user_id,)).fetchone(); where.append('ltr.doctor_id=?' if d else '1=0'); params += [d['id']] if d else []
    if role=='Patient':
        p=conn.execute('SELECT id FROM patients WHERE user_id=?',(user_id,)).fetchone(); where.append('ltr.patient_id=?' if p else '1=0'); params += [p['id']] if p else []
    if role=='Lab' and filter_key=='assigned':
        s=conn.execute('SELECT id FROM lab_staff WHERE user_id=?',(user_id,)).fetchone(); where.append('ltr.assigned_lab_staff_id=?' if s else '1=0'); params += [s['id']] if s else []
    fmap={'pending':"ltr.workflow_status='Requested'",'sample_collected':"ltr.workflow_status='Sample Collected'",'in_processing':"ltr.workflow_status='In Processing'",'ready':"ltr.workflow_status='Report Ready'",'delivered':"ltr.workflow_status='Delivered'",'urgent':"ltr.priority='Urgent'",'delayed':"ltr.is_delayed=1 AND ltr.workflow_status!='Delivered'"}
    if filter_key in fmap: where.append(fmap[filter_key])
    if today_only: where.append('date(ltr.requested_date)=?'); params.append(today())
    if department: where.append('lower(COALESCE(ltr.department,"")) LIKE ?'); params.append(f'%{department.lower()}%')
    if test_type: where.append('lower(COALESCE(ltr.test_type,"")) LIKE ?'); params.append(f'%{test_type.lower()}%')
    if date_from: where.append('date(ltr.requested_date)>=date(?)'); params.append(date_from)
    if date_to: where.append('date(ltr.requested_date)<=date(?)'); params.append(date_to)
    if query:
        q=f'%{query.lower()}%'; where.append('(lower(ltr.test_id) LIKE ? OR lower(ltr.patient_name) LIKE ? OR lower(COALESCE(ltr.doctor_name,"")) LIKE ? OR lower(COALESCE(ltr.department,"")) LIKE ? OR lower(ltr.test_type) LIKE ? OR lower(COALESCE(ltr.lab_name,"")) LIKE ?)'); params.extend([q,q,q,q,q,q])
    rows=conn.execute(f'''SELECT ltr.id,ltr.test_id,ltr.patient_id,ltr.patient_name,COALESCE(ltr.patient_age,p.age) AS patient_age,COALESCE(ltr.gender,p.gender) AS gender,ltr.doctor_id,ltr.doctor_name,ltr.department,ltr.appointment_id,ltr.lab_id,ltr.lab_name,ltr.test_type,ltr.test_category,ltr.priority,ltr.requested_date,ltr.sample_collected_at AS sample_collection_time,ltr.processing_started_at AS processing_start_time,ltr.result_entered_at,ltr.report_generated_at,ltr.report_ready_at AS report_ready_time,ltr.delivered_at AS delivery_time,ltr.workflow_status AS status,ltr.workflow_status,ltr.sample_status,ltr.processing_status,ltr.result_status,ltr.symptoms_or_reason,ltr.remarks,ltr.assigned_lab_staff_id,ls.full_name AS assigned_lab_staff,ltr.report_id,ltr.report_file_path,ltr.is_delayed,ltr.due_at,ltr.updated_at,ltr.expected_tat_hours,ltr.actual_tat_minutes,ltr.tat_breached,ltr.ai_summary,ltr.follow_up_recommendation,ltr.criticality_level,(SELECT COUNT(*) FROM lab_test_results lr WHERE lr.test_id=ltr.id) AS result_count FROM lab_test_requests ltr LEFT JOIN patients p ON p.id=ltr.patient_id LEFT JOIN lab_staff ls ON ls.id=ltr.assigned_lab_staff_id WHERE {' AND '.join(where)} ORDER BY datetime(ltr.requested_date) DESC,ltr.id DESC LIMIT 500''',params).fetchall()
    conn.close(); return [dict(r) for r in rows]

def get_lab_queue_summary(role=None,user_id=None):
    rows=list_lab_requests(role=role,user_id=user_id)
    return {'total_requests':len(rows),'pending':len([r for r in rows if r['workflow_status']=='Requested']),'sample_collected':len([r for r in rows if r['workflow_status']=='Sample Collected']),'processing':len([r for r in rows if r['workflow_status']=='In Processing']),'ready':len([r for r in rows if r['workflow_status']=='Report Ready']),'delivered':len([r for r in rows if r['workflow_status']=='Delivered']),'urgent':len([r for r in rows if r['priority']=='Urgent']),'delayed':len([r for r in rows if r['is_delayed']])}

def create_lab_request(patient_id,test_type,doctor_id=None,requested_by_role='Doctor',requested_by_user_id=None,priority='Normal',appointment_id=None):
    conn=get_db_connection(); p=conn.execute('SELECT id,full_name,age,gender,symptoms,assigned_doctor_id,department FROM patients WHERE id=?',(patient_id,)).fetchone()
    if not p: conn.close(); return {'success':False,'message':'Patient not found'}
    if doctor_id is None: doctor_id=p['assigned_doctor_id']
    d=conn.execute('SELECT id,full_name,department FROM doctors WHERE id=?',(doctor_id,)).fetchone()
    if not d: conn.close(); return {'success':False,'message':'Doctor mapping not found'}
    lab=resolve_lab(conn,test_type); staff=resolve_staff(conn,lab['id'],requested_by_user_id); s,pr,rr=DER['Requested']; due=(datetime.now()+timedelta(hours=lab['turnaround_hours'] or 24)).isoformat(sep=' ')
    rid=conn.execute('''INSERT INTO lab_test_requests(test_id,patient_id,patient_name,patient_age,gender,doctor_id,doctor_name,department,lab_id,lab_name,test_type,test_category,priority,symptoms_or_reason,requested_date,appointment_id,requested_by,requested_by_role,requested_by_user_id,assigned_lab_staff_id,sample_status,processing_status,result_status,workflow_status,due_at,remarks,created_at,updated_at) VALUES('TEMP',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'Requested',?,?,?,?)''',(p['id'],p['full_name'],p['age'],p['gender'],d['id'],d['full_name'],d['department'] or p['department'],lab['id'],lab['lab_name'],test_type,lab['test_category'],'Urgent' if str(priority).lower()=='urgent' else 'Normal',p['symptoms'] or test_type,today(),appointment_id,requested_by_role,requested_by_role,requested_by_user_id,staff['id'] if staff else None,s,pr,rr,due,'Requested from order flow',now(),now())).lastrowid
    tid=f'TEST{rid:05d}'; conn.execute('UPDATE lab_test_requests SET test_id=? WHERE id=?',(tid,rid))
    leg=conn.execute('''INSERT INTO lab_tests(test_code,test_name,category_id,category,patient_id,patient_name,doctor_id,ordered_date,test_date,status,test_type,flags,ai_analysis,confidence,report_content,result_summary,remarks,cost,lab_staff_id) VALUES(?,?,1,?,?,?,?,?,?, 'Processing',?,'Normal','Queued from lab role',90,'Pending','Pending','Requested',800,?)''',(tid,test_type,lab['test_category'],p['id'],p['full_name'],d['id'],today(),today(),test_type,staff['id'] if staff else None)).lastrowid
    conn.execute('UPDATE lab_test_requests SET legacy_test_id=? WHERE id=?',(leg,rid)); conn.execute('INSERT INTO lab_orders(order_number,lab_test_id,patient_id,doctor_id,ordered_date,status,remarks) VALUES(?,?,?,?,?,?,?)',(f'LABORD{rid:05d}',leg,p['id'],d['id'],today(),'requested','Requested'))
    append_hist(conn,rid,None,'Requested',requested_by_user_id,requested_by_role,'Lab request created'); conn.commit(); row=fetch_req(conn,rid); conn.close(); notify(row,'Requested')
    return {'success':True,'message':'Lab request created successfully','request_id':rid,'test_id':tid}

def save_lab_test_results(request_id,results,observations='',updated_by_role='Lab',updated_by_user_id=None):
    conn=get_db_connection(); row=fetch_req(conn,request_id)
    if not row: conn.close(); return {'success':False,'message':'Lab request not found'}
    vals=[]
    for i,it in enumerate(results or [],1):
        n=str(it.get('parameter_name','')).strip(); v=str(it.get('parameter_value','')).strip()
        if not n or not v: continue
        ab=str(it.get('abnormal_flag','')).lower() in ('1','true','yes','y','abnormal')
        vals.append((f'RES-{request_id:05d}-{i}',request_id,n,v,it.get('normal_range'),it.get('unit'),1 if ab else 0,it.get('comments'),now()))
    if not vals: conn.close(); return {'success':False,'message':'No valid result values provided'}
    conn.execute('DELETE FROM lab_test_results WHERE test_id=?',(request_id,)); conn.executemany('INSERT INTO lab_test_results(result_id,test_id,parameter_name,parameter_value,normal_range,unit,abnormal_flag,comments,created_at) VALUES(?,?,?,?,?,?,?,?,?)',vals)
    conn.execute('UPDATE lab_test_requests SET result_status=?,result_entered_at=?,remarks=COALESCE(?,remarks),updated_by_user_id=?,updated_by_role=?,updated_at=? WHERE id=?',('Result Entered',now(),observations or None,updated_by_user_id,updated_by_role,now(),request_id))
    _upsert_tat(conn, request_id)
    conn.commit(); conn.close()
    analyze_diagnostic_insights(request_id, actor_user_id=updated_by_user_id, actor_role=updated_by_role)
    _audit('RESULT_ENTERED','lab_test_requests',request_id,None,json.dumps({'result_count':len(vals)}),updated_by_user_id,updated_by_role,'dashboard')
    return {'success':True,'message':'Result values saved'}

def build_report(conn,row,remarks=''):
    rs=conn.execute('SELECT parameter_name,parameter_value,normal_range,unit,abnormal_flag,comments FROM lab_test_results WHERE test_id=? ORDER BY id',(row['id'],)).fetchall()
    if not rs: return None,None
    lines=[]; ab=False
    for r in rs:
        fg='ABNORMAL' if r['abnormal_flag'] else 'Normal'; ab=ab or bool(r['abnormal_flag']); lines.append(f"- {r['parameter_name']}: {r['parameter_value']} {r['unit'] or ''} | Range: {r['normal_range'] or '-'} | {fg}")
        if r['comments']: lines.append(f"  Comment: {r['comments']}")
    content=(f"Hospital Name: MediCore Hospital\nReport ID: LAB-{row['test_id']}\nPatient Details: {row['patient_name']} (Patient ID: {row['patient_id']})\nDoctor Details: {row['doctor_name'] or '-'} ({row['department'] or '-'})\nLab Name: {row['lab_name'] or '-'}\nTest Name: {row['test_type']}\nTest Values:\n"+'\n'.join(lines)+f"\nObservations: {remarks or row['remarks'] or 'Reviewed by lab staff.'}\nGenerated By: {row['assigned_lab_staff'] or 'Lab Staff'}\nGenerated Date and Time: {now()}\nStatus: Report Ready\nSignature: ____________________\n")
    return content,('Abnormal values found' if ab else 'Values within normal range')

def create_or_update_report(conn,row,remarks=''):
    content,summary=build_report(conn,row,remarks)
    if not content: return None,False,'Cannot generate report before entering result values.'
    ex=conn.execute('SELECT id FROM reports WHERE lab_test_request_id=? LIMIT 1',(row['id'],)).fetchone(); title=f"{row['test_type']} Lab Report"
    if ex and row['workflow_status'] in ('Report Ready','Delivered') and row['correction_allowed']!=1: return ex['id'],False,'Duplicate report generation not allowed.'
    if ex:
        rid=ex['id']
        prev=conn.execute('SELECT detailed_content, summary FROM reports WHERE id=?',(rid,)).fetchone()
        ver=conn.execute('SELECT COALESCE(MAX(version_number),0)+1 FROM lab_report_versions WHERE report_id=?',(rid,)).fetchone()[0]
        conn.execute('INSERT INTO lab_report_versions(version_id,report_id,lab_test_request_id,version_number,report_content,ai_summary,follow_up_recommendation,change_reason,edited_by_user_id,edited_by_role,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(f'VER-{rid}-{ver}',rid,row['id'],ver,prev['detailed_content'] if prev else None,prev['summary'] if prev else None,row['follow_up_recommendation'] if 'follow_up_recommendation' in row.keys() else None,remarks or 'Updated report content',row['updated_by_user_id'] or row['assigned_lab_staff_user_id'],row['updated_by_role'] or 'Lab',now()))
        conn.execute('UPDATE reports SET summary=?,detailed_content=?,lab_results=?,doctor_notes=?,updated_at=?,report_date=? WHERE id=?',(summary,content,content,remarks or 'Reviewed by lab',now(),today(),rid))
    else:
        rid=conn.execute('''INSERT INTO reports(patient_id,doctor_id,appointment_id,lab_test_request_id,report_title,department,title,report_type,diagnosis,symptoms,medical_history,prescription,lab_results,doctor_notes,summary,detailed_content,file_path,report_date,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,'Lab',?,?,?,'-',?,?,?, ?,NULL,?,'ready',?,?)''',(row['patient_id'],row['doctor_id'],row['appointment_id'],row['id'],title,row['department'] or 'Diagnostics',title,f"{row['test_type']} result ready",row['symptoms_or_reason'] or row['test_type'],row['symptoms_or_reason'] or '-',content,remarks or 'Reviewed by lab',summary,content,today(),now(),now())).lastrowid
        conn.execute('INSERT INTO lab_report_versions(version_id,report_id,lab_test_request_id,version_number,report_content,ai_summary,follow_up_recommendation,change_reason,edited_by_user_id,edited_by_role,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(f'VER-{rid}-1',rid,row['id'],1,content,summary,row['follow_up_recommendation'] if 'follow_up_recommendation' in row.keys() else None,'Initial report generation',row['updated_by_user_id'] or row['assigned_lab_staff_user_id'],row['updated_by_role'] or 'Lab',now()))
    conn.execute('''INSERT INTO lab_reports(report_number,lab_test_id,lab_test_request_id,result_summary,remarks,report_content,test_values,generated_at,generated_by_user_id) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(lab_test_request_id) DO UPDATE SET result_summary=excluded.result_summary,remarks=excluded.remarks,report_content=excluded.report_content,test_values=excluded.test_values,generated_at=excluded.generated_at,generated_by_user_id=excluded.generated_by_user_id''',(f'LABREQREP{row['id']:05d}',row['legacy_test_id'],row['id'],summary,remarks or 'Finalized report',content,content,now(),row['updated_by_user_id'] or row['assigned_lab_staff_user_id']))
    return rid,True,'Report generated'

def update_lab_request_status(request_id,target_status,updated_by_role,updated_by_user_id=None,note=''):
    conn=get_db_connection(); row=fetch_req(conn,request_id)
    if not row: conn.close(); return {'success':False,'message':'Lab request not found'}
    if target_status not in FLOW: conn.close(); return {'success':False,'message':'Invalid status'}
    ci,ti=FLOW.index(row['workflow_status']),FLOW.index(target_status)
    if target_status=='Report Ready' and not has_results(conn,request_id): conn.close(); return {'success':False,'message':'Cannot mark report ready before result values are entered.'}
    if target_status=='Delivered' and row['workflow_status']!='Report Ready': conn.close(); return {'success':False,'message':'Cannot mark delivered before report is ready.'}
    if ti<ci and not (target_status=='In Processing' and row['workflow_status'] in ('Report Ready','Delivered') and row['correction_allowed']==1): conn.close(); return {'success':False,'message':f"Invalid update: cannot move backward from {row['workflow_status']}."}
    if ti-ci>1: conn.close(); return {'success':False,'message':f"Invalid update: follow status order after {row['workflow_status']}."}
    rep=row['report_id']
    if target_status=='Report Ready':
        rep,_,m=create_or_update_report(conn,row,note)
        if not rep: conn.rollback(); conn.close(); return {'success':False,'message':m}
    d=now(); ds={'sample_collected_at':d if target_status in ('Sample Collected','In Processing','Report Ready','Delivered') else None,'processing_started_at':d if target_status in ('In Processing','Report Ready','Delivered') else None,'report_generated_at':d if target_status in ('Report Ready','Delivered') else None,'report_ready_at':d if target_status in ('Report Ready','Delivered') else None,'delivered_at':d if target_status=='Delivered' else None}
    s,p,r=DER[target_status]
    conn.execute('''UPDATE lab_test_requests SET workflow_status=?,sample_status=?,processing_status=?,result_status=?,sample_collected_at=COALESCE(sample_collected_at,?),processing_started_at=COALESCE(processing_started_at,?),report_generated_at=COALESCE(report_generated_at,?),report_ready_at=COALESCE(report_ready_at,?),delivered_at=COALESCE(delivered_at,?),report_id=COALESCE(?,report_id),correction_count=CASE WHEN ?='In Processing' AND workflow_status IN ('Report Ready','Delivered') THEN correction_count+1 ELSE correction_count END,updated_by_user_id=?,updated_by_role=?,remarks=COALESCE(?,remarks),updated_at=?,is_delayed=CASE WHEN due_at IS NOT NULL AND datetime('now')>due_at AND ?!='Delivered' THEN 1 ELSE 0 END WHERE id=?''',(target_status,s,p,r,ds['sample_collected_at'],ds['processing_started_at'],ds['report_generated_at'],ds['report_ready_at'],ds['delivered_at'],rep,target_status,updated_by_user_id,updated_by_role,note or None,now(),target_status,request_id))
    row2=fetch_req(conn,request_id); append_hist(conn,request_id,row['workflow_status'],target_status,updated_by_user_id,updated_by_role,note)
    _upsert_tat(conn, request_id)
    if row2['legacy_test_id']:
        st='Completed' if target_status in ('Report Ready','Delivered') else 'Processing'
        conn.execute('UPDATE lab_tests SET status=?,sample_collected_date=COALESCE(sample_collected_date,?),report_date=CASE WHEN ? IN ("Report Ready","Delivered") THEN COALESCE(report_date,?) ELSE report_date END,remarks=?,result_summary=? WHERE id=?',(st,today(),target_status,today(),note or f'Updated to {target_status}',f'Status: {target_status}',row2['legacy_test_id']))
        conn.execute('UPDATE lab_orders SET status=?,sample_collected_date=COALESCE(sample_collected_date,?),report_date=CASE WHEN ? IN ("Report Ready","Delivered") THEN COALESCE(report_date,?) ELSE report_date END,remarks=? WHERE lab_test_id=?',(target_status.lower().replace(' ','_'),today(),target_status,today(),note or f'Updated to {target_status}',row2['legacy_test_id']))
    conn.commit(); conn.close(); notify(row2,target_status)
    if target_status=='In Processing':
        try: _consume_inventory_for_test(request_id,row2['test_type'],actor_user_id=updated_by_user_id,actor_role=updated_by_role)
        except Exception: pass
    if target_status=='Report Ready':
        create_lab_ready_notifications(patient_id=row2['patient_id'],patient_user_id=row2['patient_user_id'],patient_name=row2['patient_name'],doctor_id=row2['doctor_id'],doctor_user_id=row2['doctor_user_id'],doctor_name=row2['doctor_name'],report_title=row2['test_type'],lab_test_request_id=row2['id'],report_id=row2['report_id'])
        analyze_diagnostic_insights(request_id, actor_user_id=updated_by_user_id, actor_role=updated_by_role)
    if row2 and row2['report_id']:
        try:
            path=generate_report_pdf(row2['report_id']); c=get_db_connection(); c.execute('UPDATE lab_test_requests SET report_file_path=? WHERE id=?',(path,row2['id'])); c.execute('INSERT INTO report_files(report_id,test_id,file_path,created_at) VALUES(?,?,?,?)',(row2['report_id'],row2['id'],path,now())); c.commit(); c.close()
        except Exception: pass
    _audit('STATUS_UPDATED','lab_test_requests',request_id,row['workflow_status'],target_status,updated_by_user_id,updated_by_role,'chatbot' if 'chat' in (note or '').lower() else 'dashboard')
    return {'success':True,'message':f'Test moved to {target_status}.','report_id':row2['report_id'] if row2 else None}

def enter_lab_result(request_id,report_content,remarks,updated_by_role,updated_by_user_id=None):
    lines=[x.strip() for x in str(report_content or '').splitlines() if x.strip()]; arr=[]
    for i,l in enumerate(lines[:20],1):
        if ':' in l: k,v=l.split(':',1); arr.append({'parameter_name':k.strip(),'parameter_value':v.strip(),'normal_range':'-','unit':'','abnormal_flag':False,'comments':remarks})
    if not arr: arr=[{'parameter_name':'Result','parameter_value':report_content or 'Entered by chatbot','normal_range':'-','unit':'','abnormal_flag':False,'comments':remarks}]
    r=save_lab_test_results(request_id,arr,remarks,updated_by_role,updated_by_user_id)
    if not r['success']: return r
    c=get_db_connection(); row=fetch_req(c,request_id); c.close()
    if not row: return {'success':False,'message':'Lab request not found'}
    if row['workflow_status']=='Requested':
        x=update_lab_request_status(request_id,'Sample Collected',updated_by_role,updated_by_user_id,'Auto sample collection');
        if not x['success']: return x
        row={'workflow_status':'Sample Collected'}
    if row['workflow_status']=='Sample Collected':
        x=update_lab_request_status(request_id,'In Processing',updated_by_role,updated_by_user_id,'Auto processing start');
        if not x['success']: return x
    return update_lab_request_status(request_id,'Report Ready',updated_by_role,updated_by_user_id,remarks or 'Result entered')

def reopen_lab_report(request_id,updated_by_role,updated_by_user_id=None,note=''):
    c=get_db_connection(); row=fetch_req(c,request_id)
    if not row: c.close(); return {'success':False,'message':'Lab request not found'}
    if row['workflow_status'] not in ('Report Ready','Delivered'): c.close(); return {'success':False,'message':'Only ready/delivered reports can be reopened.'}
    if row['correction_allowed']!=1: c.close(); return {'success':False,'message':'Correction is not allowed for this report.'}
    c.execute('UPDATE lab_test_requests SET workflow_status=?,processing_status=?,result_status=?,report_ready_at=NULL,delivered_at=NULL,correction_count=correction_count+1,updated_by_user_id=?,updated_by_role=?,remarks=?,updated_at=? WHERE id=?',('In Processing','Processing','Processing',updated_by_user_id,updated_by_role,note or 'Reopened for correction',now(),request_id)); append_hist(c,request_id,row['workflow_status'],'In Processing',updated_by_user_id,updated_by_role,note or 'Reopened for correction'); c.commit(); c.close(); return {'success':True,'message':'Report reopened and moved to In Processing.'}

def get_lab_request_results(request_id):
    c=get_db_connection(); r=c.execute('SELECT id,result_id,parameter_name,parameter_value,normal_range,unit,abnormal_flag,comments,created_at FROM lab_test_results WHERE test_id=? ORDER BY id',(request_id,)).fetchall(); c.close(); return [dict(x) for x in r]

def get_lab_request_history(request_id):
    c=get_db_connection(); r=c.execute('SELECT h.id AS history_id,h.lab_test_request_id AS test_id,h.previous_status,h.new_status,h.updated_by_user_id AS updated_by,h.updated_by_role AS updated_role,h.created_at AS timestamp,h.note FROM lab_status_history h WHERE h.lab_test_request_id=? ORDER BY h.id DESC',(request_id,)).fetchall(); c.close(); return [dict(x) for x in r]

def get_patient_lab_status(user_id):
    rows=list_lab_requests(role='Patient',user_id=user_id)
    return [{'id':r['id'],'test_id':r['test_id'],'test_type':r['test_type'],'requested_date':r['requested_date'],'status':r['workflow_status'],'sample_status':r['sample_status'],'processing_status':r['processing_status'],'result_status':r['result_status'],'priority':r['priority'],'report_id':r['report_id']} for r in rows]

def get_admin_lab_overview():
    rows=list_lab_requests(role='Administrator'); t=today()
    return {'pending_tests':len([r for r in rows if r['workflow_status']=='Requested']),'sample_collected':len([r for r in rows if r['workflow_status']=='Sample Collected']),'processing':len([r for r in rows if r['workflow_status']=='In Processing']),'urgent_tests':len([r for r in rows if r['priority']=='Urgent' and r['workflow_status']!='Delivered']),'completed_today':len([r for r in rows if r['workflow_status']=='Delivered' and str(r['updated_at']).startswith(t)]),'delayed_reports':len([r for r in rows if r['is_delayed'] and r['workflow_status']!='Delivered'])}

def get_lab_staff_workload():
    c=get_db_connection(); rows=c.execute('''SELECT ls.id,ls.full_name,COUNT(ltr.id) AS total_assigned,SUM(CASE WHEN ltr.workflow_status IN ('Requested','Sample Collected','In Processing') THEN 1 ELSE 0 END) AS active_items,SUM(CASE WHEN ltr.priority='Urgent' AND ltr.workflow_status!='Delivered' THEN 1 ELSE 0 END) AS urgent_items FROM lab_staff ls LEFT JOIN lab_test_requests ltr ON ltr.assigned_lab_staff_id=ls.id GROUP BY ls.id,ls.full_name ORDER BY active_items DESC,total_assigned DESC''').fetchall(); c.close(); return [dict(r) for r in rows]

def get_critical_alerts(today_only=False, unread_only=False):
    c=get_db_connection(); where=['1=1']; params=[]
    if today_only: where.append("date(created_at)=date('now')")
    if unread_only: where.append('is_read=0')
    rows=c.execute(f'''SELECT alert_id,lab_test_request_id,patient_id,doctor_id,severity,title,message,is_read,created_at FROM critical_alerts WHERE {' AND '.join(where)} ORDER BY datetime(created_at) DESC,id DESC LIMIT 100''',params).fetchall(); c.close(); return [dict(r) for r in rows]

def get_patient_medical_history(patient_id):
    c=get_db_connection()
    rows=c.execute('''SELECT pmh.id,pmh.entry_type,pmh.title,pmh.details,pmh.created_at,ltr.test_id,ltr.test_type,ltr.workflow_status,d.full_name AS doctor_name FROM patient_medical_history pmh LEFT JOIN lab_test_requests ltr ON ltr.id=pmh.related_test_id LEFT JOIN doctors d ON d.id=ltr.doctor_id WHERE pmh.patient_id=? ORDER BY datetime(pmh.created_at) DESC,pmh.id DESC LIMIT 100''',(patient_id,)).fetchall()
    if not rows:
        rows=c.execute('''SELECT ltr.id,ltr.test_id,ltr.test_type,ltr.workflow_status,ltr.requested_date AS created_at,d.full_name AS doctor_name FROM lab_test_requests ltr LEFT JOIN doctors d ON d.id=ltr.doctor_id WHERE ltr.patient_id=? ORDER BY datetime(ltr.requested_date) DESC,ltr.id DESC LIMIT 100''',(patient_id,)).fetchall()
        out=[{'entry_type':'lab','title':f"{r['test_type']} ({r['workflow_status']})",'details':f"Test {r['test_id']} by {r['doctor_name'] or '-'}",'created_at':r['created_at'],'test_id':r['test_id'],'test_type':r['test_type'],'workflow_status':r['workflow_status'],'doctor_name':r['doctor_name']} for r in rows]
    else:
        out=[dict(r) for r in rows]
    c.close(); return out

def get_result_trends(patient_id, parameter_name=None):
    c=get_db_connection(); where=['ltr.patient_id=?']; params=[patient_id]
    if parameter_name: where.append('lower(lres.parameter_name) LIKE ?'); params.append(f'%{parameter_name.lower()}%')
    rows=c.execute(f'''SELECT lres.parameter_name,lres.parameter_value,lres.normal_range,lres.unit,ltr.requested_date,ltr.test_type FROM lab_test_results lres JOIN lab_test_requests ltr ON ltr.id=lres.test_id WHERE {' AND '.join(where)} ORDER BY date(ltr.requested_date)''',params).fetchall(); c.close(); return [dict(r) for r in rows]

def get_lab_performance_metrics():
    c=get_db_connection(); t=today()
    total_today=c.execute("SELECT COUNT(*) FROM lab_test_requests WHERE date(requested_date)=?",(t,)).fetchone()[0]
    pending=c.execute("SELECT COUNT(*) FROM lab_test_requests WHERE workflow_status='Requested'").fetchone()[0]
    processing=c.execute("SELECT COUNT(*) FROM lab_test_requests WHERE workflow_status='In Processing'").fetchone()[0]
    ready=c.execute("SELECT COUNT(*) FROM lab_test_requests WHERE workflow_status='Report Ready'").fetchone()[0]
    delivered=c.execute("SELECT COUNT(*) FROM lab_test_requests WHERE workflow_status='Delivered'").fetchone()[0]
    critical=c.execute("SELECT COUNT(*) FROM critical_alerts WHERE date(created_at)=date('now') AND severity='Critical'").fetchone()[0]
    delayed=c.execute("SELECT COUNT(*) FROM lab_test_requests WHERE tat_breached=1 OR is_delayed=1").fetchone()[0]
    avg_tat=c.execute('SELECT AVG(actual_tat_minutes) FROM lab_test_requests WHERE actual_tat_minutes IS NOT NULL').fetchone()[0] or 0
    common=c.execute('SELECT test_type,COUNT(*) c FROM lab_test_requests GROUP BY test_type ORDER BY c DESC LIMIT 5').fetchall()
    c.close()
    return {'total_tests_today':total_today,'pending_tests':pending,'in_processing':processing,'ready_reports':ready,'delivered_reports':delivered,'critical_alerts':critical,'delayed_reports':delayed,'average_tat_minutes':round(avg_tat,2),'most_common_tests':[dict(r) for r in common]}

def get_low_stock_lab_items():
    c=get_db_connection()
    rows=c.execute("SELECT id,item_name,quantity,min_stock_level,unit,availability_status FROM inventory_items WHERE lower(storage_location) LIKE '%lab%' AND quantity<=min_stock_level ORDER BY quantity ASC LIMIT 50").fetchall()
    c.close(); return [dict(r) for r in rows]

def book_lab_slot(patient_id, slot_date, slot_time, lab_room='LAB-COUNTER-1', actor_user_id=None, actor_role='Lab', lab_test_request_id=None, doctor_id=None):
    c=get_db_connection()
    slot=c.execute('SELECT id,status FROM lab_slots WHERE slot_date=? AND slot_time=? AND COALESCE(lab_room,"")=? LIMIT 1',(slot_date,slot_time,lab_room)).fetchone()
    if slot and slot['status']!='available': c.close(); return {'success':False,'message':'Selected slot is already booked.'}
    if not slot:
        sid=f'SLOT-{slot_date}-{slot_time.replace(":","")}-{abs(hash(lab_room))%99}'
        c.execute('INSERT INTO lab_slots(slot_id,slot_date,slot_time,lab_room,status,created_at) VALUES(?,?,?,?,?,?)',(sid,slot_date,slot_time,lab_room,'available',now()))
        slot=c.execute('SELECT id,status FROM lab_slots WHERE slot_id=?',(sid,)).fetchone()
    ap_ref=f'LABAPT-{patient_id}-{datetime.now().strftime("%H%M%S")}'
    c.execute('INSERT INTO lab_appointments(appointment_ref,patient_id,doctor_id,lab_test_request_id,slot_id,status,reason,created_by_user_id,created_by_role,created_at,updated_at) VALUES(?,?,?,?,?,"Booked",?,?,?,?,?)',(ap_ref,patient_id,doctor_id,lab_test_request_id,slot['id'],'Sample collection booking',actor_user_id,actor_role,now(),now()))
    c.execute('UPDATE lab_slots SET status="booked" WHERE id=?',(slot['id'],))
    c.execute('INSERT INTO patient_medical_history(patient_id,related_test_id,entry_type,title,details,created_at) VALUES(?,?,?,?,?,?)',(patient_id,lab_test_request_id,'lab_slot','Lab slot booked',f'{slot_date} {slot_time} at {lab_room}',now()))
    p=c.execute('SELECT user_id,full_name,assigned_doctor_id FROM patients WHERE id=?',(patient_id,)).fetchone()
    c.commit(); c.close()
    if p and p['user_id']:
        try:
            create_notification_record(category='lab_slot',title='Lab slot booked',message=f'Your lab slot is booked for {slot_date} {slot_time}.',patient_id=patient_id,doctor_id=doctor_id or p['assigned_doctor_id'],user_id=p['user_id'],audience_role='Patient',related_lab_test_request_id=lab_test_request_id)
        except Exception:
            pass
    _audit('LAB_SLOT_BOOKED','lab_appointments',ap_ref,None,json.dumps({'slot_date':slot_date,'slot_time':slot_time}),actor_user_id,actor_role,'chatbot')
    return {'success':True,'message':f'Lab slot booked for {slot_date} {slot_time}.','appointment_ref':ap_ref}

def reschedule_lab_slot(appointment_ref, slot_date, slot_time, lab_room='LAB-COUNTER-1', actor_user_id=None, actor_role='Lab'):
    c=get_db_connection(); ap=c.execute('SELECT id,slot_id FROM lab_appointments WHERE appointment_ref=?',(appointment_ref,)).fetchone()
    if not ap: c.close(); return {'success':False,'message':'Lab appointment not found.'}
    new_slot=c.execute('SELECT id,status FROM lab_slots WHERE slot_date=? AND slot_time=? AND COALESCE(lab_room,"")=? LIMIT 1',(slot_date,slot_time,lab_room)).fetchone()
    if new_slot and new_slot['status']!='available': c.close(); return {'success':False,'message':'Requested slot is not available.'}
    if not new_slot:
        sid=f'SLOT-{slot_date}-{slot_time.replace(":","")}-{abs(hash(lab_room))%99}'
        c.execute('INSERT INTO lab_slots(slot_id,slot_date,slot_time,lab_room,status,created_at) VALUES(?,?,?,?,?,?)',(sid,slot_date,slot_time,lab_room,'available',now()))
        new_slot=c.execute('SELECT id,status FROM lab_slots WHERE slot_id=?',(sid,)).fetchone()
    c.execute('UPDATE lab_slots SET status="available" WHERE id=?',(ap['slot_id'],)); c.execute('UPDATE lab_slots SET status="booked" WHERE id=?',(new_slot['id'],))
    c.execute('UPDATE lab_appointments SET slot_id=?,status="Rescheduled",updated_at=? WHERE id=?',(new_slot['id'],now(),ap['id']))
    c.commit(); c.close(); _audit('LAB_SLOT_RESCHEDULED','lab_appointments',appointment_ref,None,json.dumps({'slot_date':slot_date,'slot_time':slot_time}),actor_user_id,actor_role,'chatbot')
    return {'success':True,'message':f'Lab slot rescheduled to {slot_date} {slot_time}.'}

def cancel_lab_slot(appointment_ref, actor_user_id=None, actor_role='Lab'):
    c=get_db_connection(); ap=c.execute('SELECT id,slot_id FROM lab_appointments WHERE appointment_ref=?',(appointment_ref,)).fetchone()
    if not ap: c.close(); return {'success':False,'message':'Lab appointment not found.'}
    c.execute('UPDATE lab_appointments SET status="Cancelled",updated_at=? WHERE id=?',(now(),ap['id'])); c.execute('UPDATE lab_slots SET status="available" WHERE id=?',(ap['slot_id'],))
    c.commit(); c.close(); _audit('LAB_SLOT_CANCELLED','lab_appointments',appointment_ref,None,'Cancelled',actor_user_id,actor_role,'chatbot')
    return {'success':True,'message':'Lab slot cancelled successfully.'}

def create_test_package(patient_id, package_code, doctor_id=None, requested_by_role='Doctor', requested_by_user_id=None):
    c=get_db_connection(); pkg=c.execute('SELECT id,package_name FROM lab_packages WHERE lower(package_code)=? OR lower(package_name)=?',(package_code.lower(),package_code.lower())).fetchone()
    if not pkg: c.close(); return {'success':False,'message':'Package not found.'}
    items=c.execute('SELECT test_name FROM lab_package_items WHERE package_id=? ORDER BY id',(pkg['id'],)).fetchall(); c.close()
    if not items: return {'success':False,'message':'Package has no items.'}
    created=[]
    for it in items:
        r=create_lab_request(patient_id,it['test_name'],doctor_id=doctor_id,requested_by_role=requested_by_role,requested_by_user_id=requested_by_user_id,priority='Normal',appointment_id=None)
        if r.get('success'): created.append(r.get('test_id'))
    return {'success':True,'message':f"{pkg['package_name']} created with {len(created)} tests.",'tests':created}

def infer_intent(m):
    s=(m or '').lower()
    if 'critical alert' in s or 'critical report' in s: return 'VIEW_CRITICAL_ALERTS'
    if 'medical history' in s or 'previous report' in s or 'last blood test' in s: return 'VIEW_MEDICAL_HISTORY'
    if 'trend' in s or 'compare latest' in s: return 'VIEW_RESULT_TRENDS'
    if 'performance' in s or 'staff handled most' in s or 'lab performance' in s: return 'VIEW_PERFORMANCE_METRICS'
    if 'book lab appointment' in s or 'book lab slot' in s or ('book slot' in s and 'lab' in s): return 'BOOK_LAB_SLOT'
    if 'reschedule lab' in s or 'reschedule slot' in s: return 'RESCHEDULE_LAB_SLOT'
    if 'cancel lab slot' in s or 'cancel slot' in s: return 'CANCEL_LAB_SLOT'
    if 'package' in s and ('create' in s or 'order' in s): return 'CREATE_TEST_PACKAGE'
    if 'package progress' in s: return 'VIEW_PACKAGE_PROGRESS'
    if 'ai summary' in s: return 'GENERATE_AI_SUMMARY'
    if 'follow-up recommendation' in s or 'generate followup' in s: return 'GENERATE_FOLLOWUP'
    if 'report history' in s or 'who edited' in s: return 'VIEW_REPORT_HISTORY'
    if 'low stock' in s or 'blocked due to low stock' in s: return 'VIEW_LOW_STOCK'
    if 'track patient flow' in s or 'waiting patients' in s or 'where is the patient' in s: return 'TRACK_PATIENT_FLOW_STAGE'
    if 'unread notification' in s or ('show' in s and 'notification' in s): return 'VIEW_NOTIFICATIONS'
    if ('notify' in s and 'ready' in s) or ('send notification' in s): return 'SEND_NOTIFICATION'
    if ('today' in s and 'test' in s) or ('today tests' in s): return 'VIEW_TODAY_TESTS'
    if ('search' in s and 'test' in s) or ('find test' in s): return 'SEARCH_TEST'
    if 'pending' in s and ('test' in s or 'request' in s): return 'VIEW_PENDING_TESTS'
    if 'urgent' in s and ('test' in s or 'request' in s): return 'VIEW_URGENT_TESTS'
    if 'ready today' in s or ('reports' in s and 'today' in s): return 'VIEW_READY_REPORTS'
    if 'delayed' in s or 'overdue' in s: return 'VIEW_DELAYED_REPORTS'
    if 'collect sample' in s or 'sample collected' in s: return 'COLLECT_SAMPLE'
    if 'in processing' in s or 'start processing' in s: return 'START_PROCESSING'
    if 'enter result' in s: return 'ENTER_RESULT'
    if 'generate report' in s: return 'GENERATE_REPORT'
    if 'mark' in s and 'ready' in s: return 'MARK_REPORT_READY'
    if 'deliver' in s: return 'MARK_DELIVERED'
    if 'history' in s: return 'VIEW_TEST_HISTORY'
    if 'doctor' in s and 'tests' in s: return 'VIEW_DOCTOR_TESTS'
    if 'patient' in s and 'tests' in s: return 'VIEW_PATIENT_TESTS'
    if 'assigned to me' in s or 'assigned tests' in s: return 'FILTER_QUEUE'
    return 'FILTER_QUEUE'

def resolve_rid(text):
    c=get_db_connection(); rid=None
    m=re.search(r'\b(\d{1,8})\b',text or '')
    if m:
        n=int(m.group(1)); r=c.execute('SELECT id FROM lab_test_requests WHERE id=? OR test_id=? LIMIT 1',(n,f'TEST{n:05d}')).fetchone(); rid=r['id'] if r else None
    if not rid:
        p=re.search(r'patient\s+([a-z\s]+)',text or '',re.IGNORECASE)
        if p:
            t=p.group(1).strip().lower(); r=c.execute('SELECT id FROM lab_test_requests WHERE lower(patient_name) LIKE ? ORDER BY id DESC LIMIT 1',(f'%{t}%',)).fetchone(); rid=r['id'] if r else None
    c.close(); return rid

def fmt(rows):
    return 'No matching tests found.' if not rows else '\n'.join([f"- {r['test_id']} | {r['patient_name']} | {r['test_type']} | {r['workflow_status']} | Priority: {r['priority']}" for r in rows[:20]])

def handle_lab_chat_command(message,role='Lab',user_id=None):
    it=infer_intent(message); rid=resolve_rid(message); text=(message or '').lower()
    if it=='VIEW_CRITICAL_ALERTS':
        rows=get_critical_alerts(today_only=('today' in text), unread_only=('unread' in text))
        if not rows: return {'success':True,'intent':it,'response':'No critical alerts found.','alerts':[]}
        return {'success':True,'intent':it,'response':'Critical alerts:\n'+'\n'.join([f"- {r['severity']} | {r['title']} | {r['message']}" for r in rows[:20]]),'alerts':rows[:20]}
    if it=='VIEW_MEDICAL_HISTORY':
        pid=None
        m=re.search(r'patient\s+([a-z\s]+)',message or '',re.IGNORECASE)
        c=get_db_connection()
        if m:
            p=c.execute('SELECT id FROM patients WHERE lower(full_name) LIKE ? ORDER BY id DESC LIMIT 1',(f"%{m.group(1).strip().lower()}%",)).fetchone(); pid=p['id'] if p else None
        if not pid and rid:
            r=c.execute('SELECT patient_id FROM lab_test_requests WHERE id=?',(rid,)).fetchone(); pid=r['patient_id'] if r else None
        c.close()
        if not pid: return {'success':False,'intent':it,'response':'Please provide patient name to view medical history.'}
        rows=get_patient_medical_history(pid)
        return {'success':True,'intent':it,'response':'Patient medical history:\n'+('\n'.join([f"- {x.get('created_at','')} | {x.get('title') or x.get('test_type','-')} | {x.get('doctor_name','-')}" for x in rows[:20]]) if rows else 'No history found.'),'history':rows[:20]}
    if it=='VIEW_RESULT_TRENDS':
        m=re.search(r'patient\s+([a-z\s]+)',message or '',re.IGNORECASE); pnm=m.group(1).strip() if m else None
        pnm_id=None
        c=get_db_connection()
        if pnm:
            p=c.execute('SELECT id FROM patients WHERE lower(full_name) LIKE ? ORDER BY id DESC LIMIT 1',(f'%{pnm.lower()}%',)).fetchone(); pnm_id=p['id'] if p else None
        c.close()
        if not pnm_id: return {'success':False,'intent':it,'response':'Please provide patient name for trend analysis.'}
        parameter=None
        for key in ['glucose','sugar','hemoglobin','cholesterol','creatinine']:
            if key in text: parameter=key; break
        rows=get_result_trends(pnm_id,parameter_name=parameter)
        if not rows: return {'success':True,'intent':it,'response':'No trend data found for this patient.','trends':[]}
        return {'success':True,'intent':it,'response':'Result trends:\n'+'\n'.join([f"- {r['requested_date']} | {r['parameter_name']}={r['parameter_value']} {r['unit'] or ''}" for r in rows[:30]]),'trends':rows[:30]}
    if it=='VIEW_PERFORMANCE_METRICS':
        met=get_lab_performance_metrics()
        top=met['most_common_tests'][0]['test_type'] if met['most_common_tests'] else '-'
        return {'success':True,'intent':it,'response':f"Lab performance: total today={met['total_tests_today']}, pending={met['pending_tests']}, processing={met['in_processing']}, ready={met['ready_reports']}, delivered={met['delivered_reports']}, critical={met['critical_alerts']}, delayed={met['delayed_reports']}, avg TAT={met['average_tat_minutes']} min, top test={top}.",'metrics':met}
    if it=='BOOK_LAB_SLOT':
        date_m=re.search(r'(20\d{2}-\d{2}-\d{2})',message or '')
        time_m=re.search(r'(\d{1,2}:\d{2})',message or '')
        p_m=re.search(r'patient\s+([a-z\s]+)',message or '',re.IGNORECASE)
        if not p_m or not date_m or not time_m: return {'success':False,'intent':it,'response':'Please provide patient name, date (YYYY-MM-DD), and slot time (HH:MM).'}
        c=get_db_connection(); p=c.execute('SELECT id,assigned_doctor_id FROM patients WHERE lower(full_name) LIKE ? ORDER BY id DESC LIMIT 1',(f"%{p_m.group(1).strip().lower()}%",)).fetchone(); c.close()
        if not p: return {'success':False,'intent':it,'response':'Patient not found for slot booking.'}
        r=book_lab_slot(p['id'],date_m.group(1),time_m.group(1),actor_user_id=user_id,actor_role=role,doctor_id=p['assigned_doctor_id']); return {'success':r['success'],'intent':it,'response':r['message']}
    if it=='RESCHEDULE_LAB_SLOT':
        ref_m=re.search(r'(LABAPT-[A-Z0-9\-]+)',message or '',re.IGNORECASE); date_m=re.search(r'(20\d{2}-\d{2}-\d{2})',message or ''); time_m=re.search(r'(\d{1,2}:\d{2})',message or '')
        if not ref_m or not date_m or not time_m: return {'success':False,'intent':it,'response':'Provide lab appointment ref, new date, and new time.'}
        r=reschedule_lab_slot(ref_m.group(1).upper(),date_m.group(1),time_m.group(1),actor_user_id=user_id,actor_role=role); return {'success':r['success'],'intent':it,'response':r['message']}
    if it=='CANCEL_LAB_SLOT':
        ref_m=re.search(r'(LABAPT-[A-Z0-9\-]+)',message or '',re.IGNORECASE)
        if not ref_m: return {'success':False,'intent':it,'response':'Please provide lab appointment reference to cancel.'}
        r=cancel_lab_slot(ref_m.group(1).upper(),actor_user_id=user_id,actor_role=role); return {'success':r['success'],'intent':it,'response':r['message']}
    if it=='CREATE_TEST_PACKAGE':
        p_m=re.search(r'patient\s+([a-z\s]+)',message or '',re.IGNORECASE)
        pkg_m=re.search(r'(diabetes package|heart health package|full body checkup|liver function package|kidney screening package|PKG-[A-Z]+)',message or '',re.IGNORECASE)
        if not p_m or not pkg_m: return {'success':False,'intent':it,'response':'Provide patient name and package name/code.'}
        c=get_db_connection(); p=c.execute('SELECT id,assigned_doctor_id FROM patients WHERE lower(full_name) LIKE ? ORDER BY id DESC LIMIT 1',(f"%{p_m.group(1).strip().lower()}%",)).fetchone(); c.close()
        if not p: return {'success':False,'intent':it,'response':'Patient not found for package creation.'}
        r=create_test_package(p['id'],pkg_m.group(1),doctor_id=p['assigned_doctor_id'],requested_by_role=role,requested_by_user_id=user_id)
        return {'success':r['success'],'intent':it,'response':r['message'],'data':r.get('tests',[])}
    if it=='VIEW_PACKAGE_PROGRESS':
        c=get_db_connection(); rows=c.execute('''SELECT ltr.test_id,ltr.patient_name,ltr.test_type,ltr.workflow_status FROM lab_test_requests ltr WHERE ltr.test_id LIKE 'PKG-%' OR ltr.remarks LIKE '%Package%' ORDER BY ltr.id DESC LIMIT 40''').fetchall(); c.close()
        return {'success':True,'intent':it,'response':'Package progress:\n'+('\n'.join([f"- {r['test_id']} | {r['patient_name']} | {r['test_type']} | {r['workflow_status']}" for r in rows]) if rows else 'No package-linked tests found.')}
    if it=='GENERATE_AI_SUMMARY':
        if not rid: return {'success':False,'intent':it,'response':'Please provide test id to generate AI summary.'}
        res=analyze_diagnostic_insights(rid,actor_user_id=user_id,actor_role=role)
        return {'success':res.get('success',False),'intent':it,'response':res.get('ai_summary') or res.get('message','Unable to generate summary.')}
    if it=='GENERATE_FOLLOWUP':
        if not rid: return {'success':False,'intent':it,'response':'Please provide test id to generate follow-up recommendation.'}
        res=analyze_diagnostic_insights(rid,actor_user_id=user_id,actor_role=role)
        return {'success':res.get('success',False),'intent':it,'response':res.get('follow_up_recommendation') or res.get('message','Unable to generate follow-up recommendation.')}
    if it=='VIEW_REPORT_HISTORY':
        if not rid: return {'success':False,'intent':it,'response':'Please provide test id to view report history.'}
        c=get_db_connection(); rows=c.execute('''SELECT version_id,version_number,edited_by_role,change_reason,created_at FROM lab_report_versions WHERE lab_test_request_id=? ORDER BY version_number DESC,id DESC''',(rid,)).fetchall(); c.close()
        return {'success':True,'intent':it,'response':'Report history:\n'+('\n'.join([f"- {r['version_id']} | v{r['version_number']} | {r['edited_by_role'] or '-'} | {r['change_reason'] or '-'} | {r['created_at']}" for r in rows]) if rows else 'No report history found.')}
    if it=='VIEW_LOW_STOCK':
        rows=get_low_stock_lab_items()
        return {'success':True,'intent':it,'response':'Low stock lab items:\n'+('\n'.join([f"- {r['item_name']} | {r['quantity']} {r['unit']} | min {r['min_stock_level']}" for r in rows]) if rows else 'No low-stock lab items.')}
    if it=='TRACK_PATIENT_FLOW_STAGE':
        c=get_db_connection(); rows=c.execute('''SELECT la.appointment_ref,p.full_name,ls.slot_date,ls.slot_time,la.status FROM lab_appointments la JOIN patients p ON p.id=la.patient_id JOIN lab_slots ls ON ls.id=la.slot_id ORDER BY ls.slot_date DESC,ls.slot_time DESC LIMIT 40''').fetchall(); c.close()
        return {'success':True,'intent':it,'response':'Lab patient flow:\n'+('\n'.join([f"- {r['appointment_ref']} | {r['full_name']} | {r['slot_date']} {r['slot_time']} | {r['status']}" for r in rows]) if rows else 'No patient flow records found.')}
    if it=='VIEW_PENDING_TESTS':
        rows=list_lab_requests(role=role if role in ('Doctor','Patient','Lab') else None,user_id=user_id,filter_key='pending')
        return {'success':True,'intent':it,'response':'Pending lab tests:\n'+fmt(rows),'data':rows[:20]}
    if it=='VIEW_URGENT_TESTS':
        rows=list_lab_requests(role=role if role in ('Doctor','Patient','Lab') else None,user_id=user_id,filter_key='urgent')
        return {'success':True,'intent':it,'response':'Urgent lab tests:\n'+fmt(rows),'data':rows[:20]}
    if it=='VIEW_TODAY_TESTS':
        rows=list_lab_requests(role=role if role in ('Doctor','Patient','Lab') else None,user_id=user_id,today_only=True)
        return {'success':True,'intent':it,'response':'Today lab queue:\n'+fmt(rows),'data':rows[:20]}
    if it=='VIEW_READY_REPORTS':
        rows=[r for r in list_lab_requests(filter_key='ready') if str(r['updated_at']).startswith(today())]
        return {'success':True,'intent':it,'response':'No reports marked ready today.' if not rows else 'Reports ready today:\n'+'\n'.join([f"- {r['test_id']} {r['patient_name']} ({r['test_type']})"+(f" | View: /report/view/{r['report_id']} | PDF: /report/download/{r['report_id']}" if r.get('report_id') else '') for r in rows[:20]]),'data':rows[:20]}
    if it=='VIEW_DELAYED_REPORTS':
        rows=list_lab_requests(filter_key='delayed')
        return {'success':True,'intent':it,'response':'Delayed/overdue tests:\n'+fmt(rows),'data':rows[:20]}
    if it=='COLLECT_SAMPLE':
        if not rid: return {'success':False,'intent':it,'response':'Test not found. Please provide a valid test id.' if re.search(r'\d+',text) else 'Please provide test id to collect sample.'}
        r=update_lab_request_status(rid,'Sample Collected',role,user_id,'Updated by chatbot'); return {'success':r['success'],'intent':it,'response':r['message']}
    if it=='START_PROCESSING':
        if not rid: return {'success':False,'intent':it,'response':'Test not found. Please provide a valid test id.' if re.search(r'\d+',text) else 'Please provide test id to start processing.'}
        r=update_lab_request_status(rid,'In Processing',role,user_id,'Processing started by chatbot'); return {'success':r['success'],'intent':it,'response':r['message']}
    if it=='ENTER_RESULT':
        if not rid: return {'success':False,'intent':it,'response':'Test not found. Please provide a valid test id.' if re.search(r'\d+',text) else 'Please provide test id and result values.'}
        r=enter_lab_result(rid,'Entered by chatbot.','Result entered by chatbot',role,user_id); txt=r['message']+(f" View: /report/view/{r['report_id']} | PDF: /report/download/{r['report_id']}" if r.get('report_id') else ''); return {'success':r['success'],'intent':it,'response':txt}
    if it in ('GENERATE_REPORT','MARK_REPORT_READY'):
        if not rid: return {'success':False,'intent':it,'response':'Test not found. Please provide a valid test id or patient name.' if re.search(r'\d+',text) else 'Please provide test id or patient name.'}
        r=update_lab_request_status(rid,'Report Ready',role,user_id,'Report ready by chatbot'); txt=r['message']+(f" View: /report/view/{r['report_id']} | PDF: /report/download/{r['report_id']}" if r.get('report_id') else ''); return {'success':r['success'],'intent':it,'response':txt}
    if it=='MARK_DELIVERED':
        if not rid: return {'success':False,'intent':it,'response':'Test not found. Please provide a valid test id.' if re.search(r'\d+',text) else 'Please provide test id to mark delivered.'}
        r=update_lab_request_status(rid,'Delivered',role,user_id,'Delivered by chatbot'); return {'success':r['success'],'intent':it,'response':r['message']}
    if it=='SEND_NOTIFICATION':
        if not rid: return {'success':False,'intent':it,'response':'Test not found. Please provide a valid test id.' if re.search(r'\d+',text) else 'Please provide test id to send report-ready notification.'}
        c=get_db_connection(); row=fetch_req(c,rid); c.close()
        if not row: return {'success':False,'intent':it,'response':'Test not found for notification.'}
        if row['workflow_status'] not in ('Report Ready','Delivered'): return {'success':False,'intent':it,'response':f"Cannot notify ready state. Current status is {row['workflow_status']}."}
        create_lab_ready_notifications(patient_id=row['patient_id'],patient_user_id=row['patient_user_id'],patient_name=row['patient_name'],doctor_id=row['doctor_id'],doctor_user_id=row['doctor_user_id'],doctor_name=row['doctor_name'],report_title=row['test_type'],lab_test_request_id=row['id'],report_id=row['report_id'])
        return {'success':True,'intent':it,'response':f"Ready notification sent for {row['test_id']} to patient, doctor, and admin."}
    if it=='VIEW_NOTIFICATIONS':
        rows,unread=get_role_notifications(role if role in ('Patient','Doctor','Lab','Administrator') else 'Lab',user_id,limit=12,unread_only=('unread' in text))
        if not rows: return {'success':True,'intent':it,'response':'No notifications found.','notifications':[]}
        lines=[f"- {x['title']}: {x['message']}" for x in rows[:12]]
        return {'success':True,'intent':it,'response':f'Notifications ({unread} unread):\n'+'\\n'.join(lines),'notifications':rows[:12]}
    if it=='VIEW_TEST_HISTORY' and rid:
        h=get_lab_request_history(rid); return {'success':True,'intent':it,'response':'No status history found.' if not h else 'Status history:\n'+'\n'.join([f"- {x['timestamp']} | {x['previous_status'] or '-'} -> {x['new_status']} | {x['updated_role']}" for x in h[:20]])}
    if it=='VIEW_PATIENT_TESTS':
        m=re.search(r'patient\s+([a-z\s]+)',message or '',re.IGNORECASE)
        if not m: return {'success':False,'intent':it,'response':'Please provide patient name.'}
        rows=list_lab_requests(query=m.group(1).strip()); return {'success':True,'intent':it,'response':'Patient tests:\n'+fmt(rows),'data':rows[:20]}
    if it=='VIEW_DOCTOR_TESTS':
        m=re.search(r'doctor\s+([a-z\s\.]+)',message or '',re.IGNORECASE)
        if not m: return {'success':False,'intent':it,'response':'Please provide doctor name.'}
        rows=list_lab_requests(query=m.group(1).strip()); return {'success':True,'intent':it,'response':'Doctor requested tests:\n'+fmt(rows),'data':rows[:20]}
    if it=='SEARCH_TEST':
        if rid:
            rows=list_lab_requests(query=f"TEST{rid:05d}")
            return {'success':True,'intent':it,'response':'Search result:\n'+fmt(rows),'data':rows[:20]}
        m_doc=re.search(r'doctor\\s+([a-z\\s\\.]+)',message or '',re.IGNORECASE)
        if m_doc:
            rows=list_lab_requests(query=m_doc.group(1).strip()); return {'success':True,'intent':it,'response':'Doctor matching tests:\n'+fmt(rows),'data':rows[:20]}
        m_pat=re.search(r'patient\\s+([a-z\\s]+)',message or '',re.IGNORECASE)
        if m_pat:
            rows=list_lab_requests(query=m_pat.group(1).strip()); return {'success':True,'intent':it,'response':'Patient matching tests:\n'+fmt(rows),'data':rows[:20]}
        return {'success':False,'intent':it,'response':'Please provide a test id, patient name, or doctor name to search.'}
    if 'assigned' in (message or '').lower() or 'me' in (message or '').lower():
        rows=list_lab_requests(role='Lab',user_id=user_id,filter_key='assigned')
        return {'success':True,'intent':it,'response':'Tests assigned to me:\n'+fmt(rows),'data':rows[:20]}
    m_dep=re.search(r'for\\s+([a-z\\s]+)\\s+(patients|department|dept)',message or '',re.IGNORECASE)
    if m_dep:
        dep=m_dep.group(1).strip(); rows=list_lab_requests(department=dep)
        return {'success':True,'intent':'FILTER_QUEUE','response':f'{dep.title()} queue:\\n'+fmt(rows),'data':rows[:20]}
    m_type=re.search(r'(pending\\s+)?([a-z\\s]+)\\s+tests',message or '',re.IGNORECASE)
    if m_type and any(k in text for k in ['microbiology','hematology','radiology','biochemistry','pathology','blood','urine']):
        tt=m_type.group(2).strip(); rows=list_lab_requests(filter_key='pending' if 'pending' in text else 'all',test_type=tt)
        return {'success':True,'intent':'FILTER_QUEUE','response':f'{tt.title()} tests:\\n'+fmt(rows),'data':rows[:20]}
    if 'cardiology' in text:
        rows=list_lab_requests(department='cardiology'); return {'success':True,'intent':'FILTER_QUEUE','response':'Cardiology queue:\n'+fmt(rows),'data':rows[:20]}
    if 'microbiology' in text:
        rows=list_lab_requests(filter_key='pending',test_type='microbiology'); return {'success':True,'intent':'FILTER_QUEUE','response':'Pending microbiology tests:\n'+fmt(rows),'data':rows[:20]}
    return {'success':True,'intent':it,'response':'Lab agent ready. Try: show pending lab tests, show urgent tests, collect sample for test 102, mark test 102 as in processing, enter result for test 102, generate report for patient Arjun, mark report ready, deliver report, show delayed reports, show tests assigned to me.'}
