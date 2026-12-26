"""Shared access policy for the existing Flask views and the native clients."""
import hashlib
import sqlite3
import re
from datetime import date
import os
import secrets
import time
from contextlib import closing
from datetime import timedelta
from pathlib import Path

from flask import jsonify, request, session, send_from_directory
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.exceptions import HTTPException
from database.db_setup import get_db_connection

MODULES = {
    'Administrator': ['appointments', 'diagnostics', 'patient-flow', 'inventory'],
    'Doctor': ['appointments', 'diagnostics', 'patient-flow'],
    'Patient': ['appointments', 'diagnostics'],
    'Lab': ['diagnostics'],
    'Receptionist': ['appointments', 'patient-flow'],
    'Inventory Staff': ['inventory'],
}
DASHBOARDS = {'Administrator': '/admin-dashboard', 'Doctor': '/doctor-dashboard',
              'Lab': '/lab-dashboard', 'Patient': '/dashboard',
              'Inventory Staff':'/inventory', 'Receptionist':'/patient-flow'}
WEB = Path(__file__).resolve().parents[1] / 'mobile_app' / 'www'


def fail(message='Access denied', code=403):
    return jsonify(success=False, message=message), code


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def hashed(value):
    return value.startswith(('scrypt:', 'pbkdf2:')) and value.count('$') == 2


def verify(stored, value):
    if hashed(stored):
        return check_password_hash(stored, value)
    return secrets.compare_digest(stored.encode(), value.encode())


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS platform_sessions (
        hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, role TEXT NOT NULL,
        expires INTEGER NOT NULL, native INTEGER NOT NULL)""")
    db.execute("CREATE TABLE IF NOT EXISTS platform_changes (id INTEGER PRIMARY KEY, version INTEGER)")
    db.execute("""CREATE TABLE IF NOT EXISTS platform_failures (
        source TEXT, at INTEGER)""")


def profile():
    role = session['role']
    return dict(name=session['full_name'], username=session['user'], role=role,
                modules=MODULES[role], dashboard=DASHBOARDS.get(role))


def login(native=False):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not all(isinstance(data.get(k), str) and
            0 < len(data[k]) <= 256 for k in ('username', 'password')):
        return fail('Enter a username and password.', 400)
    now = int(time.time())
    source = digest(request.remote_addr or 'local')
    with closing(get_db_connection()) as db, db:
        schema(db)
        db.execute('DELETE FROM platform_failures WHERE at < ?', (now - 300,))
        if db.execute('SELECT count(*) FROM platform_failures WHERE source=?', (source,)).fetchone()[0] >= 15:
            return fail('Too many attempts. Try again in five minutes.', 429)
        db.commit()
        u = db.execute('SELECT * FROM users WHERE username=? AND is_active=1',
                       (data['username'].strip(),)).fetchone()
        if not u or u['role'] not in MODULES or data.get('role', u['role']) != u['role'] or not verify(u['password'], data['password']):
            db.execute('INSERT INTO platform_failures VALUES (?,?)', (source, now))
            return fail('Invalid credentials or role', 401)
        if not hashed(u['password']):
            db.execute('UPDATE users SET password=? WHERE id=? AND password=?',
                       (generate_password_hash(data['password']), u['id'], u['password']))
        token = secrets.token_urlsafe(32)
        db.execute('DELETE FROM platform_sessions WHERE expires<=? OR hash=?',
                   (now, digest(session.get('sid', ''))))
        db.execute('INSERT INTO platform_sessions VALUES (?,?,?,?,?)',
                   (digest(token), u['id'], u['role'], now + 28800, native))
        session.clear()
        session.update(user=u['username'], user_id=u['id'], role=u['role'],
                       full_name=u['full_name'], user_name=u['full_name'], sid=token)
        result = profile()
        if native:
            session.clear()
            result['token'] = token
        return jsonify(success=True, redirect=DASHBOARDS[u['role']], **result)


def revoke():
    if session.get('sid'):
        with closing(get_db_connection()) as db, db:
            db.execute('DELETE FROM platform_sessions WHERE hash=?', (digest(session['sid']),))
    session.clear()


def authorize():
    path, endpoint = request.path, request.endpoint
    if endpoint == 'static':
        if request.view_args['filename'] in ('patient_dashboard_fix.js', 'role_chat_widget.js', 'hsas-responsive.css', 'hsas-display.js', 'chat-scroll.js'):
            return
        if not session.get('sid') or not request.view_args['filename'].startswith('reports/'):
            return fail()
    bearer = request.headers.get('Authorization', '')
    if request.method not in ('GET', 'HEAD', 'OPTIONS') and not bearer:
        # A local HTTPS tunnel terminates TLS before forwarding to Flask.
        origin = request.headers.get('Origin')
        public_https = 'https://' + request.host
        if origin and origin not in (request.host_url.rstrip('/'), public_https):
            return fail()
        if request.headers.get('Sec-Fetch-Site') == 'cross-site':
            return fail()
    if request.is_json and request.method in ('POST','PUT','PATCH'):
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return fail('Expected a JSON object.', 400)
        if any(isinstance(v,str) and ('\x00' in v or len(v)>16000) for v in data.values()):
            return fail('Invalid field length or content.', 400)
        if endpoint in ('signup','create_doctor_account','create_lab_account','admin_users_api') and request.method=='POST':
            if not all(isinstance(data.get(k),str) and data[k].strip() for k in ('username','password','email','full_name')) or not 8<=len(data['password'].strip())<=256 or '@' not in data['email']:
                return fail('Enter name, username, valid email and at least 8 password characters.',400)
        for key in ('stock_level','new_stock_level','min_stock_level','max_stock_level','age'):
            if key in data and data[key] not in (None,'') and (not str(data[key]).isascii() or not str(data[key]).isdigit() or int(data[key])>(130 if key=='age' else 100000000)):
                return fail('Invalid '+key.replace('_',' '),400)
        if any(isinstance(v,str) and ('<' in v or '>' in v) for k,v in data.items() if k in ('username','full_name','patient_name','item_name','test_type','department','supplier','category','unit')):
            return fail('Invalid characters in name.',400)
    if endpoint in ('landing', 'login', 'signup', 'native_login', 'workspace_asset', None):
        return
    native = bool(bearer)
    if native:
        session.clear()
    sid = bearer.removeprefix('Bearer ') if native else session.get('sid')
    api = path.startswith(('/api/', '/chat/'))
    if not sid:
        session.clear()
        if api or endpoint=='static':
            return fail('Sign in required.', 401)
        return
    with closing(get_db_connection()) as db:
        schema(db)
        user = db.execute("""SELECT u.* FROM users u JOIN platform_sessions s ON s.user_id=u.id
                WHERE s.hash=? AND s.native=? AND s.expires>? AND u.role=s.role AND u.is_active=1""",
                (digest(sid), native, int(time.time()))).fetchone()
        if not user or user['role'] not in MODULES:
            session.clear()
            if api or endpoint=='static':
                return fail('Session expired.', 401)
            return
        if endpoint=='static':
            from flask import redirect
            filename=request.view_args['filename'].split('/',1)[1]
            matches=[r['id'] for r in db.execute('SELECT id,file_path FROM reports WHERE file_path IS NOT NULL') if os.path.basename(r['file_path'].replace(chr(92),'/'))==filename]
            if len(matches)!=1:
                return fail()
            return redirect('/reports/'+str(matches[0])+'/download')
        role = user['role']
        if native:
            session.update(user=user['username'], role=role, user_id=user['id'],
                           user_name=user['full_name'], full_name=user['full_name'], sid=sid)
        if endpoint=='create_appointment_api' and role in ('Receptionist','Administrator','Doctor'):
            data=request.get_json()
            code=data.get('patient_id')
            if isinstance(code,str) and not code.isdigit():
                found=db.execute("SELECT id FROM patients WHERE patient_id=? COLLATE NOCASE",(code.strip(),)).fetchone()
                if not found:
                    return fail('Patient not found.',404)
                data['patient_id']=found['id']
        if role in ('Receptionist', 'Inventory Staff'):
            common = ('/api/v1/revision','/workspace','/logout','/api/v1/me','/api/v1/logout','/api/v1/password',
                      '/api/notifications','/api/user-role')
            permitted = ('/api/inventory/', '/inventory/') if role == 'Inventory Staff' else (
                '/api/appointments/', '/api/patient-flow/', '/api/v1/patients/',
                '/api/departments/', '/api/doctors/', '/appointment/', '/patient-flow/')
            if role=='Receptionist' and endpoint in ('chat_patient_flow','role_chatbot_api'):
                message=(request.get_json().get('message') or '').strip()
                if not message:
                    return fail('Enter a message.',400)
                from services.chatbot_engine import _detect_intent, process_chatbot_message
                if endpoint=='chat_patient_flow':
                    intent=_detect_intent('patient_flow',message)
                    if intent not in ('BED_AVAILABILITY','QUEUE_STATUS','FLOW_ALERTS'):
                        return fail('Reception can check queue status, bed availability and flow alerts.')
                    return jsonify(process_chatbot_message(role,user['id'],message,forced_role='patient_flow'))
                from agents.appointment_agent import get_appointment_stats, get_all_appointments
                if 'appointment' not in message.lower() or re.search(r'\b(cancel|book|delete|reschedule|update)\b',message,re.I):
                    return fail('Use appointment management for changes. Ask for upcoming appointments or appointment totals.')
                if re.search(r'\b(stats|totals?|summary|count)\b',message,re.I):
                    stats=get_appointment_stats(role,user['id'])
                    return jsonify(success=True,reply='Appointment summary',table={'columns':['Measure','Count'],'rows':list(stats.items())})
                today=date.today().isoformat()
                visits=[row for row in get_all_appointments(role,user['id']) if row['appointment_date']>=today and ('today' not in message.lower() or row['appointment_date']==today)]
                visits.sort(key=lambda row:(row['appointment_date'],row['appointment_time']))
                fields=['appointment_id','patient_name','doctor_name','appointment_date','appointment_time','status']
                return jsonify(success=True,reply=f'{len(visits)} appointments. Showing up to 50.',
                               table={'columns':fields,'rows':[[row[k] for k in fields] for row in visits[:50]]})
            if role=='Inventory Staff' and endpoint=='role_chatbot_api':
                from agents.inventory_agent import handle_inventory_chat_command
                msg=(request.get_json().get('message') or '').strip()
                if not msg:
                    return fail('Enter a message.',400)
                result=handle_inventory_chat_command(msg,role,user['id'])
                return jsonify({**result,'reply':result.get('response') or result.get('message')})
            if path not in common and not (path+'/').startswith(permitted+('/api/notifications/',)):
                return fail()
            if role == 'Receptionist' and (endpoint in ('allocate_bed_api','discharge_patient_api') or
                    endpoint == 'patient_flow_transition_api' and (request.get_json() or {}).get('stage') not in ('Waiting','Called for consultation')):
                return fail()
        for module in ('appointments','diagnostics'):
            if (path.startswith('/api/'+module) or path=='/'+module.rstrip('s') or path=='/'+module) and module not in MODULES[role]:
                return fail()
        if role=='Doctor' and endpoint in ('lab_patient_history_api','lab_trends_api','create_lab_test','add_test','create_appointment_api','doctor_create_lab_request_api'):
            pid=(request.view_args or {}).get('patient_id') or (request.get_json(silent=True) or {}).get('patient_id')
            if not db.execute('SELECT 1 FROM patients p JOIN doctors d ON d.id=p.assigned_doctor_id WHERE p.id=? AND d.user_id=?',(pid,user['id'])).fetchone():
                return fail()
        if endpoint == 'upload_report_api' and role not in ('Lab','Administrator'):
            return fail()
        if endpoint == 'delete_appointment' and role == 'Doctor' and not db.execute(
                'SELECT 1 FROM appointments a JOIN doctors d ON d.id=a.doctor_id WHERE a.id=? AND d.user_id=?',
                (request.view_args['appointment_id'],user['id'])).fetchone():
            return fail()
        if endpoint in ('get_report','update_lab_test_status','update_test','lab_test_report_history_api') and role in ('Patient','Doctor'):
            tid = (request.view_args or {}).get('test_id') or (request.get_json(silent=True) or {}).get('test_id')
            table, field = ('patients','patient_id') if role=='Patient' else ('doctors','doctor_id')
            if not db.execute(f'SELECT 1 FROM lab_test_requests t JOIN {table} u ON u.id=t.{field} WHERE t.id=? AND u.user_id=?',
                              (tid,user['id'])).fetchone():
                return fail()


def install(app):
    app.config.update(SECRET_KEY=os.getenv('HSAS_SECRET_KEY') or secrets.token_hex(32),
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax',
                      SESSION_COOKIE_SECURE=os.getenv('HSAS_HTTPS')=='1',
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=8), MAX_CONTENT_LENGTH=2_000_000)
    app.before_request(authorize)

    @app.after_request
    def protect(response):
        if session.get('sid') and request.method in ('POST','PUT','DELETE','PATCH') and response.status_code<300:
            with closing(get_db_connection()) as db, db:
                db.execute('INSERT INTO platform_changes VALUES (1,1) ON CONFLICT(id) DO UPDATE SET version=version+1')
        if request.headers.get('Authorization'):
            session.clear()
        response.headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
                                 'X-Frame-Options':'SAMEORIGIN','Referrer-Policy':'same-origin'})
        if response.status_code==500 and request.path.startswith(('/api/','/chat/')):
            response.set_data(app.json.dumps(dict(success=False,message='Service unavailable. Please retry.')))
            response.mimetype='application/json'
        return response

    @app.errorhandler(Exception)
    def error(exc):
        if isinstance(exc, HTTPException):
            if request.path.startswith('/api/'):
                return fail(exc.name, exc.code)
            return exc
        if isinstance(exc, (KeyError, ValueError, TypeError)) and request.method!='GET':
            return fail('Invalid or missing input.',400)
        app.logger.exception('Request failed at %s',request.endpoint)
        return fail('Service unavailable.',500)

    @app.post('/api/v1/login')
    def native_login():
        return login(True)

    @app.post('/api/v1/logout')
    def native_logout():
        revoke()
        return jsonify(success=True)

    @app.get('/api/v1/revision')
    def revision():
        with closing(get_db_connection()) as db:
            return jsonify(version=db.execute('SELECT coalesce(max(version),0) FROM platform_changes').fetchone()[0])

    @app.get('/api/v1/me')
    def me():
        return jsonify(profile())

    @app.post('/api/v1/password')
    def change_password():
        d=request.get_json()
        if not isinstance(d.get('password'),str) or not 12<=len(d['password'])<=256 or not isinstance(d.get('current'),str):
            return fail('Use 12 to 256 characters.',400)
        with closing(get_db_connection()) as db, db:
            uid=session['user_id']
            stored=db.execute('SELECT password FROM users WHERE id=?',(uid,)).fetchone()[0]
            if not verify(stored,d['current']):
                return fail('Incorrect current password.',403)
            db.execute('UPDATE users SET password=? WHERE id=?',(generate_password_hash(d['password']),uid))
            db.execute('DELETE FROM platform_sessions WHERE user_id=? AND hash<>?',(uid,digest(session['sid'])))
        return jsonify(success=True)

    @app.post('/api/v1/patients')
    def register_patient():
        if session['role'] not in ('Administrator','Receptionist'):
            return fail()
        data=request.get_json()
        fields=('full_name','gender','date_of_birth','phone','email','address','city',
                'emergency_contact_name','emergency_contact_phone','doctor_id')
        if any(not isinstance(data.get(k),str) or not data[k].strip() or len(data[k])>200
               or '<' in data[k] or '>' in data[k] for k in fields):
            return fail('Complete all patient details.',400)
        name,gender,dob,phone,email,address,city,emergency,contact,doctor=[data[k].strip() for k in fields]
        born=date.fromisoformat(dob)
        today=date.today()
        age=today.year-born.year-((today.month,today.day)<(born.month,born.day))
        if not 0<=age<=130 or not re.fullmatch(r'[^@ ]+@[^@ ]+[.][^@ ]+',email) or not all(
                re.fullmatch(r'[+0-9 ()-]{7,24}',x) for x in (phone,contact)):
            return fail('Check the birth date, email and phone numbers.',400)
        with closing(get_db_connection()) as db, db:
            doctor=db.execute('SELECT id,department_id,department FROM doctors WHERE id=?',(doctor,)).fetchone()
            if not doctor:
                return fail('Choose an existing doctor.',400)
            code='PAT'+secrets.token_hex(5).upper()
            try:
                cur=db.execute("""INSERT INTO patients(patient_id,name,full_name,age,gender,blood_group,
                    contact,phone,email,address,city,emergency_contact_name,emergency_contact_phone,
                    date_of_birth,registration_date,assigned_doctor_id,assigned_department_id,department,status)
                    VALUES (?,?,?,?,?,'Unknown',?,?,?,?,?,?,?,?,?,?,?,?,'outpatient')""",
                    (code,name,name,age,gender,phone,phone,email,address,city,emergency,contact,
                     dob,today.isoformat(),doctor['id'],doctor['department_id'],doctor['department']))
            except sqlite3.IntegrityError:
                return fail('Check for an existing registration with this phone or email.',409)
            return jsonify(success=True,id=cur.lastrowid,patient_id=code,message='Registered '+code),201

    @app.cli.command('set-password')
    def set_password():
        import click
        username=click.prompt('Username')
        password=click.prompt('New password',hide_input=True,confirmation_prompt=True)
        if not 12<=len(password)<=256:
            raise click.ClickException('Use 12 to 256 characters.')
        with closing(get_db_connection()) as db, db:
            schema(db)
            user=db.execute('SELECT id FROM users WHERE username=?',(username,)).fetchone()
            if not user:
                raise click.ClickException('Unknown username')
            db.execute('UPDATE users SET password=? WHERE id=?',(generate_password_hash(password),user['id']))
            db.execute('DELETE FROM platform_sessions WHERE user_id=?',(user['id'],))

    @app.get('/api/v1/patients')
    def patients_lookup():
        if session['role'] not in ('Administrator','Doctor','Receptionist'):
            return fail()
        with closing(get_db_connection()) as db:
            q='%'+request.args.get('q','')[:80]+'%'
            return jsonify([dict(r) for r in db.execute("""SELECT id,patient_id,full_name FROM patients
                WHERE (full_name LIKE ? OR patient_id LIKE ?) AND (?!='Doctor' OR assigned_doctor_id IN
                (SELECT id FROM doctors WHERE user_id=?)) ORDER BY full_name LIMIT 50""",
                (q,q,session['role'],session['user_id']))])

    @app.context_processor
    def role_navigation():
        return {'home_path': DASHBOARDS.get(session.get('role'), '/login')}

    @app.get('/workspace')
    def workspace():
        from flask import redirect
        if 'user' not in session:
            return redirect('/login')
        return redirect(DASHBOARDS[session['role']])

    @app.get('/workspace-assets/<name>')
    def workspace_asset(name):
        return send_from_directory(WEB/'workspace-assets',name)

    @app.cli.command('hash-passwords')
    def migrate():
        with closing(get_db_connection()) as db:
            for uid,password in db.execute('SELECT id,password FROM users').fetchall():
                if not hashed(password):
                    with db:
                        db.execute('UPDATE users SET password=? WHERE id=? AND password=?',
                                   (generate_password_hash(password),uid,password))

