"""Integration harness. All writes go to an isolated in-memory SQLite backup."""
import os
import sqlite3
import unittest
from datetime import date, timedelta
from unittest.mock import patch

os.environ['HSAS_DISABLE_EMAIL']='1'
os.environ.pop('GEMINI_API_KEY', None)
from database import db_setup
from services.platform_access import MODULES

def fixture():
    original=sqlite3.connect
    source=original('file:'+db_setup.DB_PATH+'?mode=ro',uri=True)
    db_setup.DB_PATH='file:hsas_testing?mode=memory&cache=shared'
    sqlite3.connect=lambda path: original(path,uri=True)
    db=db_setup.get_db_connection()
    source.backup(db)
    source.close()
    for role in MODULES:
        user=db.execute('SELECT id FROM users WHERE role=? AND is_active=1 ORDER BY id LIMIT 1',(role,)).fetchone()
        if user:
            db.execute("UPDATE users SET username=?,password='test-only-password' WHERE id=?",(role,user[0]))
        else:
            db.execute("INSERT INTO users(username,password,role,email,full_name) VALUES (?,'test-only-password',?,?,?)",(role,role,role+'@example.invalid',role))
    db.commit()
    import app
    return db,app.app

def credentials(role):
    return dict(username=role,password='test-only-password',role=role)


class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db,cls.app=fixture()

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def setUp(self):
        self.web=self.app.test_client()
        self.phone=self.app.test_client()
        self.assertEqual(self.web.post('/login',json=credentials('Administrator')).status_code,200)
        self.login('Administrator')

    def login(self,role):
        response=self.phone.post('/api/v1/login',json=credentials(role))
        self.assertEqual(response.status_code,200)
        self.headers={'Authorization':'Bearer '+response.json['token']}

    def request(self,path,data=None,method=None):
        r=self.phone.open('/api/'+path,method=method or ('POST' if data is not None else 'GET'),json=data,headers=self.headers)
        self.assertEqual(r.status_code,200,path)
        if isinstance(r.json,dict):
            self.assertTrue(r.json.get('success',True),r.json.get('message'))
        return r.json

    def test_roles(self):
        for role, modules in MODULES.items():
            self.login(role)
            self.assertEqual(self.request('v1/me')['modules'],modules)
            for key,path in [('appointments','appointments'),('inventory','inventory'),('diagnostics','diagnostics/tests'),('patient-flow','patient-flow/entries')]:
                self.assertEqual(self.phone.get('/api/'+path,headers=self.headers).status_code,200 if key in modules else 403,role+path)
            self.assertEqual(self.phone.get('/api/admin/users',headers=self.headers).status_code,200 if role=='Administrator' else 403)
            self.request('patient/notifications' if role=='Patient' else 'notifications')
            client=self.app.test_client()
            result=client.post('/login',json=credentials(role))
            with client.get('/workspace') as view:
                self.assertEqual(view.status_code,302)
                self.assertEqual(view.location,result.json["dashboard"])
            if result.json['dashboard']:
                self.assertEqual(client.get(result.json['dashboard']).status_code,200)
            self.assertEqual(client.get('/logout').status_code,302)
            self.assertEqual(client.get('/api/v1/me').status_code,401)

    def test_auth(self):
        self.assertEqual(self.phone.get('/api/v1/me').status_code,401)
        self.assertEqual(self.phone.post('/api/v1/login',json={'username':'Administrator','password':'wrong'}).status_code,401)
        self.assertEqual(self.web.get('/static/reports/test.pdf').status_code,403)
        self.assertEqual(self.web.post('/api/inventory/add',json=[],headers={'Origin':'https://other.invalid'}).status_code,403)
        self.assertEqual(self.web.put('/api/inventory/1/update',json={'stock_level':-1}).status_code,400)
        self.assertEqual(self.web.post('/api/appointments/create',json={}).status_code,400)
        self.assertTrue(self.db.execute("SELECT password FROM users WHERE username='Administrator'").fetchone()[0].startswith('scrypt:'))
        self.request('v1/logout',{})
        self.assertEqual(self.phone.get('/api/v1/me',headers=self.headers).status_code,401)

    def test_inventory(self):
        self.login('Inventory Staff')
        item=self.request('inventory')[0]
        count=item['stock_level']+1
        old=self.web.get('/api/v1/revision').json
        self.request(f"inventory/{item['id']}/update",dict(stock_level=count),'PUT')
        self.assertNotEqual(self.web.get('/api/v1/revision').json,old)
        self.assertEqual(next(x for x in self.web.get('/api/inventory').json if x['id']==item['id'])['stock_level'],count)

    def test_booking(self):
        self.login('Receptionist')
        day=str(date.today()+timedelta(days=14))
        doc=self.request('appointments/doctors')[0]['id']
        patient=self.request('v1/patients')[0]['id']
        slot=self.request(f'appointments/slots?doctor_id={doc}&date={day}')['slots'][0]
        d=dict(doctor_id=doc,patient_id=patient,appointment_date=day,appointment_time=slot)
        self.request('appointments/create',d)
        self.assertFalse(self.phone.post('/api/appointments/create',headers=self.headers,json=d).json['success'])
        row=next(r for r in self.web.get('/api/appointments').json if r['appointment_date']==day and r['doctor_id']==doc and r['appointment_time']==slot)
        self.request('appointments/'+str(row['id']),method='DELETE')

    def test_chat_booking_and_changes(self):
        patient=self.app.test_client()
        other=self.app.test_client()
        for client in (patient,other):
            client.post('/login',json=credentials('Patient'))
        def talk(msg,client=patient):
            r=client.post('/chat/patient',json={'message':msg})
            self.assertEqual(r.status_code,200)
            return r.json
        for client in (patient,other):
            self.assertIn('department',talk('book appointment',client)['reply'].lower())
            self.assertTrue(talk('Cardiology',client)['table']['rows'])
            slots=talk('1',client)
            self.assertRegex(slots['reply'],r'\d{2}/\d{2}/\d{4}.*[AP]M')
            self.assertIn('Confirm booking',talk('1',client)['reply'])
        self.assertIn('booked successfully',talk('yes')['reply'])
        self.assertIn('no longer available',talk('yes',other)['reply'])
        ap=self.db.execute("SELECT * FROM appointments WHERE booking_source='chatbot' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(self.db.execute("SELECT count(*) FROM appointments WHERE doctor_id=? AND appointment_date=? AND appointment_time=? AND lower(status) NOT IN ('cancelled','no-show')",(ap['doctor_id'],ap['appointment_date'],ap['appointment_time'])).fetchone()[0],1)
        for operation, expected in [('reschedule','rescheduled'),('cancel','cancelled')]:
            rows=talk(operation+' appointment')['table']['rows']
            self.assertTrue(rows)
            selected=talk(ap['appointment_id'])
            if operation=='reschedule':
                self.assertIn('slot',selected['reply'].lower())
                selected=talk('1')
            self.assertIn('confirm',selected['reply'].lower())
            self.assertIn(expected+' successfully',talk('yes')['reply'])
            row=self.db.execute('SELECT status FROM appointments WHERE id=?',(ap['id'],)).fetchone()
            self.assertEqual(row[0].lower(),expected)
        messages=self.db.execute("SELECT audience_role,count(*) FROM notifications WHERE message LIKE ? GROUP BY audience_role",(ap['appointment_id']+'%',)).fetchall()
        self.assertEqual(dict(messages),{'Doctor':3,'Patient':3})
        history=patient.get('/api/patient/chat-history').json['history']
        self.assertTrue(any('cancelled successfully' in h['message'] for h in history))
        self.assertTrue(any(ap['appointment_id'] in row['message'] for row in patient.get('/api/patient/notifications').json['notifications']))
        # Also verify two distinct patients contesting the exact same slot.
        second_user=self.db.execute("""SELECT u.id,u.username FROM users u JOIN patients p ON p.user_id=u.id
            WHERE u.role='Patient' AND u.is_active=1 AND u.username!='Patient'
            AND p.id NOT IN (SELECT patient_id FROM appointments WHERE department_id=? AND appointment_date>=date('now') AND lower(status) NOT IN ('cancelled','no-show'))
            ORDER BY u.id LIMIT 1""",(ap['department_id'],)).fetchone()
        self.assertIsNotNone(second_user)
        self.db.execute("UPDATE users SET password='test-only-password' WHERE id=?",(second_user['id'],))
        self.db.commit()
        second=self.app.test_client()
        self.assertEqual(second.post('/login',json=dict(username=second_user['username'],password='test-only-password',role='Patient')).status_code,200)
        for client in (patient,second):
            self.assertIn('department',talk('book appointment',client)['reply'].lower())
            self.assertTrue(talk('Cardiology',client)['table']['rows'])
            slots=talk('1',client)
            self.assertRegex(slots['reply'],r'\d{2}/\d{2}/\d{4}.*[AP]M')
            self.assertIn('Confirm booking',talk('1',client)['reply'])
        self.assertIn('booked successfully',talk('yes',patient)['reply'])
        self.assertIn('no longer available',talk('yes',second)['reply'])
        contested=self.db.execute("SELECT * FROM appointments WHERE booking_source='chatbot' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(self.db.execute("SELECT count(*) FROM appointments WHERE doctor_id=? AND appointment_date=? AND appointment_time=? AND lower(status) NOT IN ('cancelled','no-show')",(contested['doctor_id'],contested['appointment_date'],contested['appointment_time'])).fetchone()[0],1)
        self.db.execute("UPDATE appointments SET status='Cancelled' WHERE id=?",(contested['id'],))
        self.db.commit()

    def test_chat_commands(self):
        for role,path,question in [
            ('Administrator','admin','show inventory status'),
            ('Administrator','patient-flow','show bed availability'),
            ('Administrator','patient-flow','queue status'),
            ('Administrator','patient-flow','show alerts'),
            ('Lab','lab','show pending tests'),
            ('Lab','diagnostic','show pending tests'),
            ('Doctor','doctor','show my patients'),
            ('Patient','patient','show my appointments')]:
            self.login(role)
            response=self.phone.post('/chat/'+path,json={'message':question},headers=self.headers)
            self.assertEqual(response.status_code,200,path)
            self.assertTrue(response.json['table']['rows'],question)
        denied=self.phone.post('/chat/admin',headers=self.headers,json={'message':'show all patients'})
        self.assertEqual(denied.status_code,403)
        self.assertEqual(self.phone.get('/api/inventory',headers=self.headers).status_code,403)

    def test_tunnel_and_limited_staff(self):
        for role,target in [('Receptionist','/patient-flow'),('Inventory Staff','/inventory')]:
            client=self.app.test_client()
            result=client.post('/login',base_url='http://hsas.example.invalid',
                    headers={'Origin':'https://hsas.example.invalid'},json=credentials(role))
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.json['redirect'],target)
            self.login(role)
            msg='show appointment summary' if role=='Receptionist' else 'low stock'
            self.request('role-chatbot',{'message':msg})
            if role=='Receptionist':
                r=self.phone.post('/chat/patient-flow',headers=self.headers,json={'message':'queue status'})
                self.assertTrue(r.json['table']['rows'])
                r=self.phone.post('/chat/patient-flow',headers=self.headers,json={'message':'discharge bed 1'})
                self.assertEqual(r.status_code,403)

    def test_report_upload_download(self):
        from pathlib import Path
        from uuid import uuid4
        import services.pdf_service as pdf
        uid=self.db.execute("SELECT id FROM users WHERE username='Patient'").fetchone()[0]
        pid=self.db.execute('SELECT id FROM patients WHERE user_id=?',(uid,)).fetchone()[0]
        self.request('diagnostics/create',dict(patient_id=pid,test_type='Fixture upload'))
        row=next(x for x in self.request('lab/queue') if x['test_type']=='Fixture upload')
        self.login('Lab')
        # Confine generated report files to an isolated test directory.
        folder=Path.cwd()/('test-pdf-'+uuid4().hex)
        try:
            with patch.object(pdf,'__file__',str(folder/'services/pdf_service.py')):
                self.request('diagnostics/upload',dict(test_id=row['id'],report_content='Fixture: 42'))
                report=self.db.execute('SELECT report_id,workflow_status FROM lab_test_requests WHERE id=?',(row['id'],)).fetchone()
                self.assertEqual(report['workflow_status'],'Report Ready')
                self.login('Patient')
                url=f"/reports/{report['report_id']}/download"
                with self.phone.get(url,headers=self.headers) as result:
                    self.assertEqual(result.status_code,200)
                    self.assertTrue(result.data.startswith(b'%PDF'))
                    self.assertIn('attachment',result.headers['Content-Disposition'])
                self.assertTrue(any(x['download_url']==url for x in self.request('patient/reports')['reports']))
                self.login('Receptionist')
                self.assertEqual(self.phone.get(url,headers=self.headers).status_code,403)
        finally:
            for file in (folder/'static/reports').glob('*.pdf'):
                file.unlink()
            for d in [folder/'static/reports',folder/'static',folder]:
                if d.exists():d.rmdir()

    def test_prescription_download(self):
        self.login('Patient')
        rows=self.request('patient/prescriptions')['prescriptions']
        self.assertTrue(rows)
        path=f"/api/patient/prescriptions/{rows[0]['id']}/download"
        r=self.phone.get(path,headers=self.headers)
        self.assertEqual(r.status_code,200)
        self.assertIn(b'Prescribed Date:',r.data)
        self.assertEqual(self.web.get(path).status_code,403)
        self.assertEqual(self.phone.get('/api/patient/prescriptions/99999999/download',headers=self.headers).status_code,404)

    def test_alerts_and_session_policy(self):
        for resource in ['inventory/alerts','inventory/expiry-alerts','inventory/reorders','inventory/suppliers/summary','patient-flow/alerts','lab/critical-alerts']:
            self.request(resource)
        self.login('Lab')
        self.db.execute("UPDATE users SET is_active=0 WHERE username='Lab'")
        self.db.commit()
        try:
            self.assertEqual(self.phone.get('/api/v1/me',headers=self.headers).status_code,401)
        finally:
            self.db.execute("UPDATE users SET is_active=1 WHERE username='Lab'")
            self.db.commit()

    def test_registration(self):
        self.login('Receptionist')
        doc=self.request('appointments/doctors')[0]
        data=dict(full_name='Test Registration',gender='Other',date_of_birth='2000-01-01',phone='555123498765',email='fixture123@example.invalid',address='Test address',city='Test city',emergency_contact_name='Contact',emergency_contact_phone='555123498769',doctor_id=str(doc['id']))
        response=self.phone.post('/api/v1/patients',headers=self.headers,json=data)
        self.assertEqual(response.status_code,201)
        patient=self.web.get('/api/v1/patients?q='+response.json['patient_id']).json[0]
        self.request('patient-flow/register',dict(patient_id=patient['id'],symptoms='Fixture'))
        self.assertEqual(self.phone.post('/api/v1/patients',headers=self.headers,json=data).status_code,409)

    def test_unavailable_ai(self):
        with patch('agents.inventory_agent.predict_inventory_restock',return_value='AI response unavailable'):
            r=self.web.post('/api/inventory/predict',json={})
            self.assertEqual(r.status_code,503)
            self.assertFalse(r.json['success'])

    def test_flow(self):
        r=self.request('patient-flow/register',dict(patient_name='Fixture Walk In',age=35,department='General Medicine',symptoms='Test'))
        row=next(x for x in self.web.get('/api/patient-flow/entries').json['entries'] if x['token']==r['token'])
        self.request('patient-flow/transition',dict(token=r['token'],stage=row['moves'][0]))
        bed=next(x for x in self.request('patient-flow/beds') if x['status']=='Available')
        patient=self.db.execute("SELECT id FROM patients WHERE id NOT IN (SELECT patient_id FROM beds WHERE patient_id IS NOT NULL) AND id NOT IN (SELECT patient_id FROM patient_flow_entries WHERE patient_id IS NOT NULL) LIMIT 1").fetchone()[0]
        self.request('patient-flow/allocate',dict(bed_id=bed['id'],patient_id=patient,estimated_discharge=str(date.today()+timedelta(days=2))))
        self.request(f"patient-flow/{bed['id']}/discharge",{})

    def test_lab(self):
        patient=self.db.execute('SELECT id FROM patients WHERE assigned_doctor_id IS NOT NULL LIMIT 1').fetchone()[0]
        self.request('diagnostics/create',dict(patient_id=patient,test_type='Fixture CBC'))
        self.login('Lab')
        row=next(x for x in self.request('lab/queue') if x['test_type']=='Fixture CBC')
        path='lab/tests/'+str(row['id'])
        for stage in ['Sample Collected','In Processing']:
            self.request(path+'/status',dict(status=stage),'PUT')
        self.request(path+'/results',dict(results=[dict(parameter_name='Fixture',parameter_value='4',normal_range='3-5',unit='units')]))
        self.request(path+'/insights',{})
        with patch('services.lab_service.generate_report_pdf',return_value='fixture.pdf'):
            self.request(path+'/status',dict(status='Report Ready'),'PUT')
        rid=self.db.execute('SELECT report_id FROM lab_test_requests WHERE id=?',(row['id'],)).fetchone()[0]
        with patch('app._resolve_report_pdf_path',return_value=__file__),patch('app.send_file',return_value='allowed'):
            self.assertEqual(self.phone.get(f'/reports/{rid}/download',headers=self.headers).status_code,200)
        self.login('Receptionist')
        self.assertEqual(self.phone.get(f'/reports/{rid}/download',headers=self.headers).status_code,403)
        self.assertTrue(any(r['id']==row['id'] for r in self.web.get('/api/diagnostics/tests').json))

    def test_report(self):
        rid=self.db.execute('SELECT id FROM reports LIMIT 1').fetchone()[0]
        import services.pdf_service as pdf
        from io import BytesIO
        from unittest.mock import mock_open
        sink=mock_open()
        with patch.object(pdf,'open',sink),patch.object(pdf.os,'makedirs'):
            pdf.generate_report_pdf(rid)
        self.assertTrue(any(call.args[0].startswith(b'%PDF') for call in sink().write.call_args_list))
        self.login('Inventory Staff')
        self.assertEqual(self.phone.get(f'/reports/{rid}/view',headers=self.headers).status_code,403)


if __name__=='__main__':
    import sys
    if '--serve' in sys.argv:
        from werkzeug.serving import make_server
        db,app=fixture()
        if '--reference' in sys.argv:
            from jinja2 import FileSystemLoader
            from pathlib import Path
            original=Path(sys.argv[sys.argv.index('--reference')+1]).resolve()
            app.jinja_loader=FileSystemLoader(original/'templates')
            app.static_folder=str(original/'static')
        server=make_server('127.0.0.1',0,app)
        print(server.server_port,flush=True)
        server.serve_forever()
    else:
        unittest.main()

