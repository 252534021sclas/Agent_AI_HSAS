"""Deterministic planner and transactional executor for durable appointment events."""
import json
import logging
import os
import statistics
import threading
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, date
from uuid import uuid4

from agents.appointment_policy import (ACTIVE, CAP, STEP, atomic, eligible, enqueue,
                                       migrate, notify, now, one, prefs, shift, stamp)

GRACE = max(1,int(os.getenv("HSAS_GRACE_MINUTES","20")))
HORIZON = max(1,min(90,int(os.getenv("HSAS_LOOKAHEAD","14"))))
INTERVAL = max(5,int(os.getenv("HSAS_SCAN_SECONDS","60")))
RETRY = max(1,int(os.getenv("HSAS_RETRY_SECONDS","300")))
RULES = "active doctor, approved shift, future slot, capacity, patient and doctor overlap, current consent"
log = logging.getLogger(__name__)


def schedule(visit):
    return datetime.fromisoformat(visit["appointment_date"]+" "+visit["appointment_time"])


def times(db, doc, day):
    slots = {r[0] for r in db.execute("SELECT slot_time FROM doctor_slots WHERE doctor_id=? AND slot_date=?", (doc["id"],day))}
    windows = list(db.execute("SELECT start_time,slot_duration_minutes FROM doctor_availability WHERE doctor_id=?", (doc["id"],)))
    for start,minutes in windows or [(doc["shift_start"],STEP)]:
        if not start or not minutes or minutes < 1:
            continue
        try:
            hour,minute = map(int,start[:5].split(":"))
        except (ValueError,TypeError):
            continue
        for i in range((hour*60+minute)%minutes,1440,minutes):
            t = f"{i//60:02}:{i%60:02}"
            if shift(db,doc,day,t):
                slots.add(t)
    return sorted(slots)


def pick(db, pid, department, first, last, at, *, doctor=None, old=None, exact=None,
         urgent=False, specialty=None, avoid=None, latest=None, period=None, explicit_move=False):
    p = prefs(db,pid)
    if explicit_move:
        p["reschedule"]=True
    if p["department_id"] and p["department_id"]!=department:
        return
    previous = one(db,"SELECT doctor_id FROM appointments WHERE patient_id=? AND department_id=? AND lower(status)='completed' ORDER BY appointment_date DESC LIMIT 1",pid,department)
    docs = list(db.execute("SELECT * FROM doctors WHERE department_id=? ORDER BY id",(department,)))
    day = max(first,at.date())
    best = None
    while day<=last:
        if not p["days"] or day.isoweekday() in p["days"]:
            for doc in docs:
                did = doc["id"]
                if did==avoid or any(d and did!=d for d in (doctor,p["doctor_id"])):
                    continue
                if specialty and doc["specialization"].casefold()!=specialty.casefold():
                    continue
                if old and did!=old["doctor_id"] and not p["reassign"]:
                    continue
                if old and not p["reschedule"] and day!=schedule(old).date():
                    continue
                clocks = [exact] if exact else times(db,doc,str(day))
                if old and schedule(old).date()==day:
                    clocks = [old["appointment_time"]]+clocks
                for clock in clocks:
                    if period and not period[0]<=clock<=period[1]:
                        continue
                    when = datetime.fromisoformat(f"{day} {clock}")
                    if (latest and when>latest) or not p["start"]<=clock<=p["end"]:
                        continue
                    if old and when!=schedule(old) and not p["reschedule"]:
                        continue
                    if old and did==old["doctor_id"] and when==schedule(old):
                        continue
                    ok = eligible(db,pid,did,str(day),clock,old["id"] if old else 0,urgent,at)
                    if not ok:
                        continue
                    load,limit,_ = ok
                    continuity = did==(old["doctor_id"] if old else previous[0] if previous else None)
                    same = bool(old and schedule(old)==when)
                    lag = delay(db,did,at) if day==at.date() else 0
                    weight = load/limit+lag/max(1,int(os.getenv("HSAS_DELAY_WEIGHT_MINUTES","60")))
                    score = (not same,when if urgent else day,not continuity,weight,when,did)
                    if best is None or score<best[0]:
                        best = score,doc,when,f"{doc['full_name']} · {when:%d/%m/%Y %I:%M %p}, load {load}/{limit}, delay {lag} min, continuity {continuity}, original time {same}"
                    break
        if best and (not old or day>=schedule(old).date()):
            break
        day += timedelta(days=1)
    return best


def audit(db,e,at,action,reason,status="done",pid=None,did=None,visit=None,count=0,prior=None,outcome=None,error=None):
    db.execute("""INSERT INTO appointment_decisions(event_id,created,patient_id,doctor_id,visit,scenario,
        action,reason,rules,prior,outcome,status,notified,error) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (e["id"],stamp(at),pid,did,visit,e["kind"],action,reason,RULES,json.dumps(prior),
         json.dumps(outcome),status,count,error))
    return {"status":status,"action":action,"reason":reason,"visit":visit}


class Plan:
    def __init__(self,db,event,at):
        self.db,self.e,self.at = db,event,at
        self.kind = event["kind"]
        self.data = json.loads(event["payload"])
        self.pid = self.data.get("patient")
        self.did = self.data.get("doctor")
        self.visit = self.data.get("visit")
        self.count = 0
        self.prior = None

    def tell(self,role,title,text,person=None):
        self.count += notify(self.db,role,title,text,person,self.at)

    def finish(self,action,reason,status="done",outcome=None):
        return audit(self.db,self.e,self.at,action,reason,status,self.pid,self.did,self.visit,self.count,self.prior,outcome)

    def review(self,reason):
        title = "Urgent scheduling review" if self.kind=="urgent" else "Appointment review"
        self.tell("Administrator",title,f"Event {self.e['id']} · {self.kind}. {reason}")
        if self.did:
            self.tell("Doctor",title,reason,self.did)
        if self.pid:
            self.tell("Patient",title,reason,self.pid)
        return self.finish("Review",reason,"review")

    def reserve(self,option,old=None,parent=None):
        db = self.db
        _,doc,when,why = option
        self.did = doc["id"]
        day,clock = str(when.date()),when.strftime("%H:%M")
        token = one(db,"SELECT coalesce(max(token_number),0)+1 FROM appointments WHERE doctor_id=? AND appointment_date=?",self.did,day)[0]
        fields = (self.did,doc["full_name"],doc["department_id"],doc["department"],day,clock,token)
        if old:
            self.prior = [old["doctor_id"],stamp(schedule(old))]
            cur = db.execute(f"""UPDATE appointments SET doctor_id=?,doctor_name=?,department_id=?,department=?,
                appointment_date=?,appointment_time=?,token_number=?,status='Rescheduled',ai_insight=?
                WHERE id=? AND {ACTIVE}""",(*fields,why,old["id"]))
            if cur.rowcount!=1:
                raise RuntimeError("Changed visit")
            if old["doctor_id"]!=self.did:
                self.tell("Doctor","Appointment reassigned",old["appointment_id"]+" transferred",old["doctor_id"])
            action = "Automatically rescheduled"
        else:
            patient = one(db,"SELECT full_name FROM patients WHERE id=?",self.pid)
            cur = db.execute("""INSERT INTO appointments(appointment_id,patient_id,patient_name,doctor_id,doctor_name,
                department_id,department,appointment_date,appointment_time,token_number,status,visit_type,booking_source,ai_insight,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,'Booked',?,?,?,?)""",
                ("APT-"+uuid4().hex[:16],self.pid,patient[0],*fields,self.kind,"chatbot" if self.kind=="chat_book" else "agent:"+self.kind,why,stamp(self.at)))
            self.visit = cur.lastrowid
            db.execute("INSERT INTO appointment_tracking(visit,parent,event) VALUES(?,?,?)",(self.visit,parent,self.e["id"]))
            action = "Automatically booked"
        db.execute("""INSERT INTO doctor_slots(doctor_id,slot_date,slot_time,slot_status,created_at,updated_at)
            VALUES(?,?,?,'Booked',?,?) ON CONFLICT(doctor_id,slot_date,slot_time)
            DO UPDATE SET slot_status='Booked',updated_at=excluded.updated_at""",(self.did,day,clock,stamp(self.at),stamp(self.at)))
        check = one(db,f"SELECT appointment_id FROM appointments WHERE id=? AND doctor_id=? AND patient_id=? AND appointment_date=? AND appointment_time=? AND {ACTIVE}",self.visit,self.did,self.pid,day,clock)
        if not check:
            raise RuntimeError("Reservation verification failed")
        msg = f"{check[0]} · {doc['department']} · {doc['full_name']} · {when:%d/%m/%Y %I:%M %p} · {doc['room_number'] or 'Hospital reception'}"
        title = f"{action} · {self.kind}"
        self.tell("Patient",title,msg,self.pid)
        self.tell("Doctor",title,msg,self.did)
        if self.kind in ("diagnostic","inpatient","followup","urgent"):
            db.execute("INSERT INTO appointment_links VALUES(?,?,?,?,?,?)",
                       (self.e["source"],self.data["record"],self.kind,self.visit,"Booked",stamp(self.at)))
            if self.kind=="inpatient":
                # Existing ward work queue is visible to authorized flow staff.
                from agents.patient_flow_agent import appointment_receipt
                appointment_receipt(db,self.data["record"],check[0],stamp(self.at))
                self.tell("Administrator","Ward consultation",msg)
                if self.data.get("item"):
                    enqueue(db,"stock:"+str(self.e["id"]),"supply",
                            dict(item=self.data["item"],day=day),"Appointment","Inventory",self.e["correlation"])
        result = self.finish(action,why,outcome=[self.did,stamp(when),check[0]])
        result["reference"] = check[0]
        return result

    def released(self):
        db,d = self.db,self.data
        doc = one(db,"SELECT * FROM doctors WHERE id=?",self.did)
        day = date.fromisoformat(d["day"])
        if not doc or datetime.fromisoformat(d["day"]+" "+d["time"])<=self.at:
            return self.finish("Closed","Released slot elapsed")
        rows = db.execute("""SELECT * FROM appointment_waitlist WHERE status='waiting' AND department_id=?
            AND ? BETWEEN first_day AND last_day AND (doctor_id IS NULL OR doctor_id=?)
            ORDER BY priority DESC,created,id""",(doc["department_id"],d["day"],self.did))
        for row in rows:
            pid = row["patient_id"]
            if not prefs(db,pid)["waitlist"]:
                continue
            if one(db,f"SELECT 1 FROM appointments WHERE patient_id=? AND department_id=? AND appointment_date BETWEEN ? AND ? AND {ACTIVE}",pid,doc["department_id"],d["day"],row["last_day"]):
                continue
            option = pick(db,pid,doc["department_id"],day,day,self.at,doctor=self.did,exact=d["time"])
            if option:
                self.pid = pid
                result = self.reserve(option)
                db.execute("UPDATE appointment_waitlist SET status='allocated',visit=? WHERE id=?",(self.visit,row["id"]))
                return result
        return self.finish("Released","No eligible opted-in waiting patient")

    def request(self):
        db,d,k = self.db,self.data,self.kind
        p = prefs(db,self.pid)
        first = self.at.date()
        last = first+timedelta(days=HORIZON)
        dep = d.get("department")
        doctor = self.did
        if k=="followup":
            r = one(db,"""SELECT * FROM consultations WHERE id=? AND patient_id=? AND doctor_id=?
                AND lower(consultation_status)='completed'""",d["record"],self.pid,doctor)
            if not r or not r["follow_up_date"]:
                return self.finish("Withdrawn","Follow-up instruction no longer active","withdrawn")
            first = last = date.fromisoformat(r["follow_up_date"])
            dep = one(db,"SELECT department_id FROM doctors WHERE id=?",doctor)[0]
        elif k=="diagnostic":
            from agents.diagnostic_agent import review_authorized
            if not review_authorized(db,d["record"],self.pid,doctor):
                return self.review("Report ownership or release changed")
        elif k=="inpatient":
            if not one(db,"SELECT 1 FROM patient_flow_entries WHERE id=? AND patient_id=? AND current_status='Admitted'",d["record"],self.pid):
                return self.review("Admission is no longer current")
            doctor = None
        elif k=="urgent":
            last = first+timedelta(days=1)
            doctor = None
        if k in ("urgent","diagnostic","inpatient","followup"):
            if not one(db,"SELECT 1 FROM doctors d JOIN users u ON d.user_id=u.id WHERE d.id=? AND u.is_active=1 AND u.role='Doctor'",self.did):
                return self.review("Clinician authority changed")
        if k=="request":
            if not (d.get("delegate") or p["select_doctor"] or doctor):
                return self.review("Automatic selection requires authorization")
            if d.get("day"):
                first = last = date.fromisoformat(d["day"])
        elif not p["followup" if k=="diagnostic" else k]:
            return self.review("Standing authorization missing or revoked")
        if one(db,f"""SELECT 1 FROM appointments WHERE patient_id=? AND department_id=?
            AND appointment_date BETWEEN ? AND ? AND datetime(appointment_date||' '||appointment_time)>? AND {ACTIVE}""",
               self.pid,dep,str(first),str(last),stamp(self.at)):
            return self.review("An upcoming visit already exists in this department")
        args = dict(doctor=doctor,exact=d.get("time"),urgent=k=="urgent",specialty=d.get("specialty"))
        if k=="urgent":
            args["latest"] = self.at+timedelta(hours=24)
        option = pick(db,self.pid,dep,first,last,self.at,**args)
        if not option and d.get("time") and not d.get("flexible"):
            audit(db,self.e,self.at,"Conflict","Requested time unavailable. No wider consent",pid=self.pid)
        if not option and d.get("time") and d.get("flexible"):
            args["exact"] = None
            option = pick(db,self.pid,dep,first,last,self.at,**args)
            audit(db,self.e,self.at,"Conflict","Requested time unavailable. Flexible alternatives checked",pid=self.pid)
        if not option:
            return self.review("No eligible appointment within the authorized window")
        responsible = self.did
        result = self.reserve(option)
        if k in ("urgent","inpatient") and responsible!=self.did:
            self.tell("Doctor","Consultation allocated",result["reference"],responsible)
        return result

    def watch(self):
        db,d,k = self.db,self.data,self.kind
        a = one(db,f"SELECT * FROM appointments WHERE id=? AND {ACTIVE}",self.visit)
        if not a or [a["doctor_id"],stamp(schedule(a))]!=d["snapshot"]:
            return self.finish("Obsolete","Appointment changed","withdrawn")
        self.pid,self.did = a["patient_id"],a["doctor_id"]
        p = prefs(db,self.pid)
        doc = one(db,"SELECT * FROM doctors WHERE id=?",self.did)
        when = schedule(a)
        delta = (when-self.at).total_seconds()
        if k.startswith("remind"):
            if not shift(db,doc,a["appointment_date"],a["appointment_time"]):
                return self.finish("Skipped","Doctor unavailable","withdrawn")
            if not p["reminders"] or not (3600<delta<=86400 if k=="remind24" else 0<delta<=3600):
                return self.finish("Skipped","Outside reminder window or opted out","withdrawn")
            message = f"{a['appointment_id']} · {doc['full_name']} · {doc['department']} · {when:%d/%m/%Y %I:%M %p} · {doc['room_number'] or 'Hospital reception'}"
            self.tell("Patient","Appointment reminder",message,self.pid)
            return self.finish("Reminder",message)
        track = one(db,"SELECT * FROM appointment_tracking WHERE visit=?",self.visit)
        if (track and (track["started"] or track["attendance"]=="present")) or one(db,
            "SELECT 1 FROM consultations WHERE appointment_id=? UNION ALL SELECT 1 FROM patient_flow_entries WHERE appointment_id=?",
            self.visit,self.visit):
            return self.finish("Protected","Arrival or consultation already recorded")
        if k=="attendance":
            if track and track["attendance"]=="absent-ready":
                return self.finish("Verified","Attendance already updated")
            self.tell("Doctor","Attendance review",a["appointment_id"]+" needs attendance and delay verification",self.did)
            return self.finish("Check attendance","Grace elapsed without confirmed arrival. Visit retained","review")
        if k=="missed":
            if delta>-GRACE*60 or not track or track["attendance"]!="absent-ready" or not shift(db,doc,a["appointment_date"],a["appointment_time"]):
                return self.review("Attendance or clinician readiness unverified")
            if delay(db,self.did,self.at):
                return self.review("Doctor delayed. Verify attendance")
            db.execute("UPDATE appointments SET status='No-Show' WHERE id=?",(self.visit,))
            self.tell("Patient","Missed appointment",a["appointment_id"],self.pid)
            self.tell("Doctor","Missed appointment",a["appointment_id"],self.did)
            option = pick(db,self.pid,a["department_id"],self.at.date(),self.at.date()+timedelta(days=HORIZON),
                          self.at,doctor=self.did)
            existing = one(db,f"""SELECT 1 FROM appointments WHERE patient_id=? AND department_id=?
                AND datetime(appointment_date||' '||appointment_time)>? AND {ACTIVE}""",self.pid,a["department_id"],stamp(self.at))
            if p["missed"] and not track["parent"] and option and not existing:
                audit(db,self.e,self.at,"No-Show","Verified absence and doctor readiness",pid=self.pid,did=self.did,visit=self.visit,count=self.count)
                return self.reserve(option,parent=self.visit)
            if option:
                self.tell("Patient","Available alternative",option[3]+" · not reserved",self.pid)
            return self.finish("No-Show","Verified absence. No further automatic booking")
        if k=="delay":
            minutes = delay(db,self.did,self.at)
            if not minutes:
                return self.finish("Recovered","Consultation completed")
            estimate = max(self.at,when)+timedelta(minutes=minutes)
            db.execute("""INSERT INTO appointment_tracking(visit,estimate) VALUES(?,?)
                ON CONFLICT(visit) DO UPDATE SET estimate=excluded.estimate""",(self.visit,stamp(estimate)))
            self.tell("Patient","Doctor delay",f"{a['appointment_id']} · estimated {estimate:%d/%m/%Y %I:%M %p}. Confirmed time {when:%I:%M %p}",self.pid)
            if not p["reassign"]:
                return self.finish("Delay estimate",f"{minutes} minutes estimated")
        elif shift(db,doc,a["appointment_date"],a["appointment_time"]):
            return self.finish("Recovered","Shift restored")
        if k=="unavailable" and delta<=0:
            return self.review("Appointment elapsed during unavailability. Check with care team")
        if not (p["reassign"] or p["reschedule"]):
            return self.review("Shift unavailable. Appointment retained pending permission")
        option = pick(db,self.pid,a["department_id"],when.date(),when.date()+timedelta(days=HORIZON),self.at,
                      old=a,specialty=doc["specialization"],avoid=self.did if k=="delay" else None,
                      latest=estimate if k=="delay" else None)
        if option:
            return self.reserve(option,old=a)
        if k=="delay":
            return self.finish("Delay estimate","No earlier authorized alternative")
        return self.review("No authorized alternative. Original appointment retained")

    def run(self):
        if self.kind=="chat_notice":
            d=self.data
            self.tell(d["role"],d["title"],d["message"],d["person"])
            if not self.count:
                raise RuntimeError("No linked recipient")
            self.db.execute("UPDATE appointment_decisions SET notified=notified+? WHERE event_id=?",(self.count,d["parent"]))
            return self.finish("Delivered",d["role"]+" in-app notification")
        if self.kind=="invalid":
            return self.review("Invalid appointment timestamp. Review required")
        if self.kind=="SLOT_AVAILABLE":
            return self.released()
        if self.kind in ("request","followup","diagnostic","inpatient","urgent"):
            return self.request()
        if self.kind in ("unavailable","delay","missed","attendance","remind24","remind1"):
            return self.watch()
        if self.kind=="supply":
            from agents.inventory_agent import appointment_supply_check
            item = self.data["item"]
            result = appointment_supply_check(self.db,item,date.fromisoformat(self.data["day"]))
            if result!="available":
                for role in ("Inventory Staff","Administrator"):
                    self.tell(role,"Consultation equipment review",f"Check item {item} for {self.data['day']}")
            return self.finish("Inventory availability",result)
        if self.kind=="forecast":
            return forecast(self)
        raise ValueError("Unknown event")


def delay(db,did,at):
    row = one(db,f"""SELECT a.appointment_date,a.appointment_time FROM appointments a JOIN appointment_tracking t
        ON a.id=t.visit WHERE a.doctor_id=? AND t.started IS NOT NULL AND {ACTIVE} ORDER BY t.started LIMIT 1""",did)
    if not row:
        return 0
    duration = one(db,"SELECT max(slot_duration_minutes) FROM doctor_availability WHERE doctor_id=?",did)[0] or STEP
    return max(0,int((at-schedule(row)).total_seconds()/60)-duration)


def forecast(plan):
    db, today = plan.db,plan.at.date()
    tomorrow = today+timedelta(days=1)
    samples = 0
    for dep,name in db.execute("SELECT id,name FROM departments"):
        rows = list(db.execute("""SELECT appointment_date,appointment_time,lower(status) FROM appointments
            WHERE department_id=? AND appointment_date>=? AND appointment_date<?""",
            (dep,str(today-timedelta(days=84)),str(today))))
        daily = Counter(r[0] for r in rows)
        days = [n for day,n in daily.items() if date.fromisoformat(day).weekday()==tomorrow.weekday()]
        if len(rows)<20 or len(days)<3:
            continue
        peak = Counter(r[1][:2] for r in rows).most_common(1)[0][0]
        weekday = Counter(date.fromisoformat(r[0]).strftime("%A") for r in rows).most_common(1)[0][0]
        counts = Counter(r[2] for r in rows)
        demand = round(statistics.mean(days),1)
        capacity = 0
        for doc in db.execute("SELECT * FROM doctors WHERE department_id=?",(dep,)):
            slots = times(db,doc,str(tomorrow))
            windows = [shift(db,doc,str(tomorrow),t) for t in slots]
            valid = [x for x in windows if x]
            if valid:
                capacity += min(len(valid),valid[0][2])
        shortage = max(0,round(demand-capacity,1))
        data = dict(department=name,target=tomorrow.strftime("%d/%m/%Y"),expected=demand,
                    capacity=capacity,shortage=shortage,peak_hour=datetime.strptime(peak,"%H").strftime("%I %p"),
                    peak_day=weekday,cancellations=counts["cancelled"],missed=counts["no-show"],
                    records=len(rows),weekday_counts=days,confidence="moderate" if len(days)>=6 and
                    statistics.pstdev(days)<=demand*.5 else "low")
        db.execute("INSERT OR IGNORE INTO appointment_predictions VALUES(?,?,?)",(str(today),dep,json.dumps(data)))
        if shortage:
            plan.tell("Administrator","Demand forecast",f"{name} · {demand} expected against {capacity} approved slots. Review peak coverage at {data['peak_hour']}.")
        samples += 1
    return plan.finish("Forecast",f"{samples} departments with sufficient historical observations",outcome=samples)


def scan(db,at):
    """The clock row and BEGIN IMMEDIATE fence concurrent pollers across processes."""
    if one(db,"SELECT 1 FROM appointment_clock WHERE task='scan' AND due>?",stamp(at)):
        return
    db.execute("INSERT OR IGNORE INTO appointment_clock VALUES('activated',?,NULL)",(stamp(at),))
    activated = one(db,"SELECT due FROM appointment_clock WHERE task='activated'")[0]
    changes = db.total_changes
    day = str(at.date())
    expired = db.execute("""UPDATE doctor_slots SET slot_status='Expired',updated_at=?
        WHERE lower(slot_status) IN ('available','urgent') AND datetime(slot_date||' '||slot_time)<=?""",(stamp(at),stamp(at))).rowcount
    db.execute("UPDATE appointment_waitlist SET status='expired' WHERE status='waiting' AND last_day<?",(day,))
    enqueue(db,"forecast:"+day,"forecast",{},at=at,priority=-1)
    for doc in db.execute("SELECT * FROM doctors"):
        key = "shift:"+str(doc["id"])
        signature = [doc["availability_status"],doc["shift_start"],doc["shift_end"],
                     bool(shift(db,doc,day,at.strftime("%H:%M"),monitor=True))]
        prev = one(db,"SELECT summary FROM appointment_clock WHERE task=?",key)
        current = json.dumps(signature)
        if prev and prev[0]!=current:
            count = notify(db,"Doctor","Shift status",f"{signature[0]} · {signature[1]} to {signature[2]}",doc["id"],at)
            db.execute("""INSERT INTO appointment_decisions(created,doctor_id,scenario,action,reason,prior,outcome,status,notified)
                VALUES(?,?,'shift','Shift changed','Approved hours or status changed',?,?,'done',?)""",
                       (stamp(at),doc["id"],prev[0],current,count))
        if not prev or prev[0]!=current:
            db.execute("INSERT OR REPLACE INTO appointment_clock VALUES(?,?,?)",(key,"",current))
    visits = list(db.execute(f"""SELECT a.*,t.attendance,t.started,t.estimate FROM appointments a
        LEFT JOIN appointment_tracking t ON t.visit=a.id WHERE {ACTIVE} AND
        (appointment_date>=? OR t.attendance='absent-ready')""",(str(at.date()-timedelta(days=1)),)))
    for a in visits:
        try:
            when = schedule(a)
        except (TypeError,ValueError):
            enqueue(db,f"invalid:{a['id']}","invalid",dict(visit=a["id"]),at=at)
            continue
        seconds = (when-at).total_seconds()
        did = a["doctor_id"]
        data = dict(visit=a["id"],patient=a["patient_id"],doctor=did,snapshot=[did,stamp(when)])
        def queue(kind,extra=""):
            enqueue(db,f"{kind}:{a['id']}:{did}:{when}:{extra}",kind,data,at=at)
        if seconds>0:
            doc = one(db,"SELECT * FROM doctors WHERE id=?",did)
            if not shift(db,doc,a["appointment_date"],a["appointment_time"]):
                queue("unavailable")
            elif seconds<=86400:
                queue("remind1" if seconds<=3600 else "remind24")
        if a["started"]:
            continue
        if -86400<seconds<=86400:
            lag = delay(db,did,at)
            if lag and when.date()==at.date() and seconds>=-GRACE*60:
                queue("delay",str(lag//15))
            elif not lag and a["estimate"]:
                db.execute("UPDATE appointment_tracking SET estimate=NULL WHERE visit=?",(a["id"],))
        if seconds<=-GRACE*60 and not delay(db,did,at):
            if a["attendance"]=="absent-ready":
                queue("missed")
            elif a["attendance"]!="present" and stamp(when)>=activated:
                queue("attendance")
    if db.total_changes>changes:
        db.execute("INSERT INTO platform_changes VALUES(1,1) ON CONFLICT(id) DO UPDATE SET version=version+1")
    db.execute("INSERT OR REPLACE INTO appointment_clock VALUES('scan',?,?)",
               (stamp(at+timedelta(seconds=INTERVAL)),json.dumps(dict(scanned=len(visits),expired=expired))))
    if expired:
        db.execute("""INSERT INTO appointment_decisions(created,scenario,action,reason,status,notified)
            VALUES(?,'expiry','Expired slots',?,'done',0)""",(stamp(at),f"{expired} unused slots passed"))


def execute(db,event,at):
    if event["state"]!="pending":
        return json.loads(event["result"] or "{}")
    db.execute("SAVEPOINT agent_action")
    try:
        result = Plan(db,event,at).run()
        db.execute("RELEASE agent_action")
    except Exception as exc:
        db.execute("ROLLBACK TO agent_action")
        db.execute("RELEASE agent_action")
        tries = event["attempts"]+1
        status = "failed" if tries>=4 else "pending"
        error = type(exc).__name__
        log.warning("Appointment event %s failed (%s)",event["id"],error)
        n = notify(db,"Administrator","Agent task failed",f"Review event {event['id']} · {error}",at=at) if status=="failed" else 0
        result = audit(db,event,at,"Retry" if tries<4 else "Escalated",error,status,count=n,error=error)
        db.execute("UPDATE appointment_events SET attempts=?,due=? WHERE id=?",(tries,stamp(at+timedelta(seconds=RETRY)),event["id"]))
    db.execute("UPDATE appointment_events SET state=?,result=? WHERE id=?",(result["status"],json.dumps(result),event["id"]))
    db.execute("INSERT INTO platform_changes VALUES(1,1) ON CONFLICT(id) DO UPDATE SET version=version+1")
    return result


def tick(at=None,limit=100):
    at = at or now()
    with atomic() as db:
        scan(db,at)
    processed = 0
    for _ in range(limit):
        with atomic() as db:
            event = one(db,"""SELECT * FROM appointment_events WHERE state='pending' AND due<=?
                ORDER BY priority DESC,id LIMIT 1""",stamp(at))
            if not event:
                break
            execute(db,event,at)
            processed += 1
    return processed


def prepare():
    from database.db_setup import get_db_connection
    with closing(get_db_connection()) as db:
        migrate(db)


def serve(stop):
    # A short renewable lease elects one scheduler across WSGI processes.
    # All committed events are also independently fenced by BEGIN IMMEDIATE.
    owner = uuid4().hex
    while not stop.is_set():
        try:
            with atomic() as db:
                at = now()
                claimed = db.execute("""INSERT INTO appointment_clock VALUES('leader',?,?)
                    ON CONFLICT(task) DO UPDATE SET due=excluded.due,summary=excluded.summary
                    WHERE appointment_clock.summary=? OR appointment_clock.due<=?""",
                    (stamp(at+timedelta(seconds=30)),owner,owner,stamp(at))).rowcount
            if claimed:
                tick()
        except Exception:
            log.exception("Appointment worker cycle failed, retrying")
        stop.wait(min(INTERVAL,10))


def start():
    stop = threading.Event()
    threading.Thread(target=serve,args=(stop,),name="appointment-monitor",daemon=True).start()
    return stop


if __name__=="__main__":
    prepare()
    serve(threading.Event())
