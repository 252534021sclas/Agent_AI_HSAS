"""Role-scoped adapters. All scheduling authority stays in the Python policy."""
import json
import re
import sqlite3
from datetime import date, datetime, timedelta
from uuid import uuid4

from flask import jsonify, request, session

from agents.appointment_ops import execute, HORIZON
from agents.appointment_policy import (DEFAULTS, FLAGS, atomic, enqueue, now, one,
                                       prefs, stamp, ACTIVE)
from services.platform_access import fail


def identity(db,role,uid):
    if role not in ("Patient","Doctor"):
        raise PermissionError
    table = "patients" if role=="Patient" else "doctors"
    row = one(db,f"SELECT * FROM {table} WHERE user_id=?",uid)
    if not row:
        raise PermissionError
    return row


def number(value):
    if type(value) not in (int,str) or not re.fullmatch(r"[1-9]\d{0,9}",str(value)):
        raise ValueError
    return int(value)


def clock(value):
    if not isinstance(value,str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",value):
        raise ValueError
    return value


def department(db,value):
    dep = number(value)
    if not one(db,"SELECT 1 FROM departments WHERE id=?",dep):
        raise ValueError
    return dep


def update(db,pid,data):
    if data.keys()-DEFAULTS.keys() or any(type(data[k])!=bool for k in FLAGS if k in data):
        raise ValueError
    old = prefs(db,pid)
    p = old | data
    if clock(p["start"])>clock(p["end"]) or not isinstance(p["days"],list) or any(
            type(v)!=int or not 1<=v<=7 for v in p["days"]):
        raise ValueError
    if p["department_id"] is not None:
        p["department_id"] = department(db,p["department_id"])
    if p["doctor_id"] is not None:
        did = p["doctor_id"] = number(p["doctor_id"])
        if not one(db,"SELECT 1 FROM doctors WHERE id=? AND (? IS NULL OR department_id=?)",did,p["department_id"],p["department_id"]):
            raise ValueError
    db.execute("INSERT OR REPLACE INTO appointment_preferences VALUES(?,?,?)",(pid,json.dumps(p),stamp(now())))
    if not p["waitlist"]:
        db.execute("UPDATE appointment_waitlist SET status='withdrawn' WHERE patient_id=? AND status='waiting'",(pid,))
    db.execute("""INSERT INTO appointment_decisions(created,patient_id,scenario,action,reason,prior,outcome,status,notified)
        VALUES(?,?,'preferences','Preferences saved','Patient instruction',?,?,'done',0)""",
               (stamp(now()),pid,json.dumps(old),json.dumps(p)))
    return p


def book(db,pid,data):
    if data.keys()-{'department','doctor','specialty','day','time','delegate','flexible','key'}:
        raise ValueError
    dep = department(db,data.get("department"))
    payload = dict(patient=pid,department=dep)
    for flag in ("delegate","flexible"):
        if type(data.get(flag,False))!=bool:
            raise ValueError
        payload[flag] = data.get(flag,False)
    if data.get("doctor"):
        payload["doctor"] = number(data["doctor"])
    if data.get("specialty"):
        if not isinstance(data["specialty"],str) or not one(db,"SELECT 1 FROM doctors WHERE department_id=? AND lower(specialization)=lower(?)",dep,data["specialty"]):
            raise ValueError
        payload["specialty"] = data["specialty"]
    if data.get("day"):
        day = date.fromisoformat(data["day"])
        if not now().date()<=day<=now().date()+timedelta(days=365):
            raise ValueError
        payload["day"] = str(day)
    if data.get("time"):
        if "day" not in payload:
            raise ValueError
        payload["time"] = clock(data["time"])
    key = data.get("key") or uuid4().hex
    if not isinstance(key,str) or not re.fullmatch(r"[\w-]{1,80}",key):
        raise ValueError
    event = enqueue(db,f"request:{pid}:{key}","request",payload,"Patient")
    if json.loads(event["payload"])!=payload:
        raise ValueError
    if event["attempts"]:
        return json.loads(event["result"])
    return execute(db,event,now())


def clinical(db,doc,data):
    kind = data["kind"]
    did = doc["id"]
    rec = number(data["record"])
    if kind in ("present","absent-ready","started","finished"):
        a = one(db,f"SELECT * FROM appointments WHERE id=? AND doctor_id=? AND {ACTIVE}",rec,did)
        if not a:
            raise PermissionError
        if kind=="absent-ready" and (datetime.fromisoformat(a["appointment_date"]+" "+a["appointment_time"])>now() or
                one(db,"SELECT 1 FROM appointment_tracking WHERE visit=? AND attendance='present'",rec)):
            raise ValueError
        started = stamp(now()) if kind=="started" else None
        db.execute("""INSERT INTO appointment_tracking(visit,attendance,started) VALUES(?,?,?)
            ON CONFLICT(visit) DO UPDATE SET attendance=excluded.attendance,started=coalesce(excluded.started,started)""",
                   (rec,"absent-ready" if kind=="absent-ready" else "present",started))
        if kind=="finished":
            db.execute("UPDATE appointments SET status='Completed' WHERE id=?",(rec,))
        db.execute("""INSERT INTO appointment_decisions(created,doctor_id,patient_id,visit,scenario,action,reason,status,notified)
            VALUES(?,?,?,?,'attendance',?,'Responsible doctor instruction','done',0)""",
                   (stamp(now()),did,a["patient_id"],rec,kind))
        return dict(status=kind,visit=rec)
    if kind=="diagnostic":
        from agents.diagnostic_agent import request_review
        row = one(db,"SELECT patient_id FROM lab_test_requests WHERE id=? AND doctor_id=?",rec,did)
        if not row:
            raise PermissionError
        return request_review(db,rec,row[0],did,doc["department_id"])
    if kind=="inpatient":
        from agents.patient_flow_agent import request_consultation
        row = one(db,"""SELECT f.patient_id FROM patient_flow_entries f JOIN patients p ON p.id=f.patient_id
                  WHERE f.id=? AND (f.doctor_id=? OR p.assigned_doctor_id=?)""",rec,did,did)
        if not row:
            raise PermissionError
        return request_consultation(db,rec,row[0],did,department(db,data["department"]),number(data["item"]) if data.get("item") else None)
    if kind=="priority":
        cur = db.execute("""UPDATE appointment_waitlist SET priority=1,clinician=? WHERE id=? AND status='waiting'
            AND department_id=? AND patient_id IN (SELECT id FROM patients WHERE assigned_doctor_id=?)""",
            (did,rec,doc["department_id"],did))
        if not cur.rowcount:
            raise PermissionError
        return dict(status="priority recorded")
    if kind=="urgent":
        row = one(db,"SELECT patient_id FROM consultations WHERE id=? AND doctor_id=?",rec,did)
        if not row:
            raise PermissionError
        return enqueue(db,f"urgent:{rec}","urgent",dict(record=rec,patient=row[0],doctor=did,
                       department=department(db,data["department"])),"Clinical",priority=100)
    raise ValueError


def handle(db,role,uid,action,data):
    if action=="activity" and role=="Administrator" and request.method=="GET":
        return dict(activity=[dict(r) for r in db.execute("""SELECT d.*,e.source,e.correlation,e.attempts
            FROM appointment_decisions d LEFT JOIN appointment_events e ON e.id=d.event_id ORDER BY d.id DESC LIMIT 150""")])
    actor = identity(db,role,uid)
    pid = actor["id"]
    if action=="clinical" and role=="Doctor" and request.method=="GET":
        return dict(departments=[list(r) for r in db.execute("SELECT id,name FROM departments ORDER BY name")])
    if action=="clinical" and role=="Doctor" and request.method=="POST":
        result = clinical(db,actor,data)
        if isinstance(result,sqlite3.Row):
            return dict(event=result["id"],state=result["state"],result=json.loads(result["result"] or "{}"))
        return result
    if role!="Patient":
        raise PermissionError
    if action=="preferences" and request.method in ("GET","PUT"):
        settings = prefs(db,pid) if request.method=="GET" else update(db,pid,data)
        return dict(preferences=settings,
            departments=[list(r) for r in db.execute("SELECT id,name FROM departments ORDER BY name")],
            doctors=[list(r) for r in db.execute("SELECT id,full_name,department_id FROM doctors ORDER BY full_name")],
            waiting=[dict(r) for r in db.execute("SELECT id,department_id,first_day,last_day FROM appointment_waitlist WHERE patient_id=? AND status='waiting'",(pid,))])
    if action=="waitlist":
        if request.method=="DELETE":
            db.execute("UPDATE appointment_waitlist SET status='withdrawn' WHERE patient_id=? AND status='waiting'",(pid,))
            return dict(status="withdrawn")
        if request.method=="POST":
            p = prefs(db,pid)
            dep = department(db,data["department"])
            if not p["waitlist"] or p["department_id"] not in (None,dep):
                raise PermissionError
            first = date.fromisoformat(data["first_day"])
            last = date.fromisoformat(data["last_day"])
            if not now().date()<=first<=last<=first+timedelta(days=90):
                raise ValueError
            cur = db.execute("""INSERT INTO appointment_waitlist(patient_id,department_id,doctor_id,first_day,last_day,created)
                VALUES(?,?,?,?,?,?)""",(pid,dep,p["doctor_id"],str(first),str(last),stamp(now())))
            return dict(waiting_id=cur.lastrowid)
    if action=="request" and request.method=="POST":
        return book(db,pid,data)
    raise PermissionError


def install(app):
    @app.route("/api/appointments/agent/<action>",methods=["GET","POST","PUT","DELETE"])
    def appointment_operations(action):
        try:
            with atomic() as db:
                result = handle(db,session["role"],session["user_id"],action,request.get_json(silent=True) or {})
            return jsonify(success=result.get("status") not in ("review","failed","pending"),**result)
        except PermissionError:
            return fail()
        except (TypeError,KeyError,ValueError,sqlite3.IntegrityError):
            return fail("Check permissions, date range, active requests and selected department.",400)


def table(title,columns,rows):
    rows = [list(r) for r in rows]
    return dict(success=True,reply=title if rows else title+" · no matching records",message=title,
                reply_type="table",type="table",columns=columns,rows=rows,table=dict(columns=columns,rows=rows))


def agent_chat(message):
    text = message.lower().strip().rstrip("?.!")
    role = session["role"]
    if role not in ("Administrator","Doctor","Patient"):
        return
    if text.startswith(('appointment agent summary','appointment agent report','appointment agent insights')):
        text = report_intent(text)
    if not re.search(r"agent|auto book|automati|doctor workload|demand prediction|missed appointments|appointment conflicts|appointment reminders|waiting.list allocation|why was|^book |^schedule ",text):
        return
    with atomic() as db:
        pid = identity(db,role,session["user_id"])["id"] if role=="Patient" else None
        did = identity(db,role,session["user_id"])["id"] if role=="Doctor" else None
        if pid and "preferences" in text:
            return table("Automatic appointment preferences",["Setting","Value"],[(k,str(v)) for k,v in prefs(db,pid).items()])
        if pid and re.match(r"^(automatically book |auto book |book |schedule )",text):
            # A bounded grammar prevents overlooked qualifiers from widening consent.
            match = re.fullmatch(r"(automatically book|auto book|book|schedule) (?:me )?(?:an? )?(?:appointment (?:for |in |with )?)?([a-z &-]+?)(?: appointment)?(?: (today|tomorrow|\d\d/\d\d/\d{4}))?",text)
            if not match or session.get("selected_family_member_id"):
                return
            prefix,subject,day = match.groups()
            explicit = "auto" in prefix
            if not explicit and not prefs(db,pid)["select_doctor"]:
                return
            dep = one(db,"SELECT id FROM departments WHERE lower(name)=?",subject)
            specialty = one(db,"SELECT department_id FROM doctors WHERE lower(specialization)=?",subject)
            if not dep and not specialty:
                from services.chatbot_engine import _department_from_symptoms
                if subject not in ("fever","cough","cold","skin rash","acne","rash","headache","stomach pain","bone pain"):
                    return
                dep = _department_from_symptoms(db,subject)
            if not dep and not specialty:
                return
            data = dict(department=dep["id"] if dep else specialty[0],delegate=explicit)
            if specialty and not dep:
                data["specialty"] = subject
            if day:
                try:
                    data["day"] = str(now().date()+timedelta(days=int(day=="tomorrow"))) if "/" not in day else str(datetime.strptime(day,"%d/%m/%Y").date())
                    if not now().date()<=date.fromisoformat(data["day"])<=now().date()+timedelta(days=365):
                        raise ValueError
                except ValueError:
                    return table("Choose a valid future date",[],[])
            result = book(db,pid,data)
            return table("Appointment request",["Outcome","Reference","Reason"],[(result["action"],result.get("reference","—"),result["reason"])])
        if "doctor workload" in text and not pid:
            return table("Doctor workload today",["Doctor","Department","Visits"],db.execute("""SELECT d.full_name,d.department,count(a.id)
                FROM doctors d LEFT JOIN appointments a ON a.doctor_id=d.id AND a.appointment_date=? AND lower(a.status) NOT IN ('cancelled','no-show')
                WHERE ? IS NULL OR d.id=? GROUP BY d.id""",(str(now().date()),did,did)))
        if "demand prediction" in text and role=="Administrator":
            items = [json.loads(r[0]) for r in db.execute("SELECT evidence FROM appointment_predictions WHERE day=(SELECT max(day) FROM appointment_predictions)")]
            fields = ["department","target","expected","capacity","shortage","peak_hour","peak_day","missed","cancellations","records","confidence"]
            return table("Appointment forecast",fields,[[item[k] for k in fields] for item in items])
        scope = " AND patient_id=?" if pid else " AND doctor_id=?" if did else ""
        args = [pid or did] if scope else []
        if "missed appointments" in text:
            return table("Missed appointments",["Appointment","Date","Time"],db.execute(
                "SELECT appointment_id,appointment_date,appointment_time FROM appointments WHERE lower(status)='no-show'"+scope+" ORDER BY appointment_date DESC LIMIT 50",args))
        if "appointment reminders" in text and not did:
            return table("Upcoming visits and reminder settings",["Appointment","Date","Time","Reminders"],
                [[r[0],r[1],r[2],str(prefs(db,r[3])["reminders"])] for r in db.execute(
                f"SELECT appointment_id,appointment_date,appointment_time,patient_id FROM appointments WHERE {ACTIVE} AND datetime(appointment_date||' '||appointment_time)>?"+scope+" ORDER BY appointment_date,appointment_time LIMIT 50",[stamp(now()),*args])])
        if "rescheduled" in text and ("automati" in text or "why was" in text):
            scope += " AND action='Automatically rescheduled'"
        elif "allocated doctor" in text or "why was" in text:
            scope += " AND action LIKE 'Automatically %'"
        elif "waiting" in text and "allocation" in text:
            scope += " AND scenario='SLOT_AVAILABLE' AND action='Automatically booked'"
        elif "conflict" in text:
            scope += " AND (action='Conflict' OR status='review')"
        elif not ("agent" in text and re.search("action|activity|execution|history",text)):
            return
        if "today" in text:
            scope += " AND date(created)=?"
            args.append(str(now().date()))
        return table("Appointment Agent decisions",["Time","Visit","Event","Action","Reason","Status"],
            db.execute("SELECT created,coalesce(visit,'-'),scenario,action,reason,status FROM appointment_decisions WHERE 1"+scope+" ORDER BY id DESC LIMIT 50",args))

def report_intent(text):
    """Gemini may choose a read-only report from vocabulary tokens, never plan writes."""
    from utils.gemini_chatbot import _client, _generate_text
    if not _client:
        return text
    terms = set(("agent appointment appointments demand predictions forecast planning allocations "
                 "staffing doctor doctors workload load capacity performance reminders history actions "
                 "events execution decisions conflict conflicts show summary upcoming today").split())
    tokens = [word for word in text.split() if word in terms]
    if len(tokens)<2:
        return text
    reports = {"load":"show doctor workload","forecast":"show appointment demand predictions",
               "activity":"show appointment agent execution history","conflicts":"show appointment conflicts",
               "reminders":"show upcoming appointment reminders"}
    try:
        selected = _generate_text("Classify hospital reporting keywords into one label only: "
                                  "load, forecast, activity, conflicts, reminders or unknown. Keywords: "
                                  +" ".join(tokens[:24])).strip().lower()
        return reports.get(selected,text)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("Gemini intent fallback: %s",type(exc).__name__)
        return text
