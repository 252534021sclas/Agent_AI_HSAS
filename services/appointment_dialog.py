"""Patient scheduling turns. Only explicit commands and live confirmations can mutate visits."""
import hashlib
import json
import logging
import re
import sqlite3
from datetime import datetime, timedelta
from uuid import uuid4

from flask import g as flask_context, jsonify, request, session
from agents import appointment_ops as ops
from agents.appointment_policy import ACTIVE, atomic, enqueue, now, one, prefs, stamp
from services import patient_language as nl
from services.platform_access import digest, fail

LOG = logging.getLogger(__name__)
FIELDS = ("patient_chat_state","patient_booking_mode","patient_pending_doctors",
          "patient_selected_doctor","patient_selected_slot","patient_pending_slots",
          "patient_booking_data","patient_pending_departments","patient_pending_appointments",
          "patient_selected_appointment","patient_pending_reschedule_slots",
          "patient_selected_reschedule_slot","patient_confirmation")
YES = {"yes","y","confirm","ok","okay","yes please","yes confirm","confirm booking","go ahead"}
PERIODS = {"morning":("06:00","11:59"),"afternoon":("12:00","16:59"),"evening":("17:00","21:59")}
PENDING = {"CONFIRM_BOOKING":"book","CONFIRM_CANCEL_APPOINTMENT":"cancel",
           "CONFIRM_RESCHEDULE_APPOINTMENT":"reschedule"}


def setup():
    with atomic() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS appointment_dialogs(
            sid TEXT PRIMARY KEY REFERENCES platform_sessions(hash) ON DELETE CASCADE,
            patient INTEGER NOT NULL REFERENCES patients(id),context TEXT NOT NULL,
            expires TEXT NOT NULL,last_event INTEGER REFERENCES appointment_events(id))""")


def text(message, **extra):
    return dict(success=True,reply=message,message=message,response=message,reply_type="text",
                table={"columns":[],"rows":[]},**extra)


def reset():
    for name in FIELDS:
        session.pop(name,None)


def persist(sid,pid):
    context = {k:session[k] for k in FIELDS if session.get(k)}
    if context.get("patient_chat_state") in PENDING:
        context.setdefault("patient_confirmation",uuid4().hex)
    with atomic() as db:
        db.execute("""INSERT INTO appointment_dialogs(sid,patient,context,expires) VALUES(?,?,?,?)
            ON CONFLICT(sid) DO UPDATE SET context=excluded.context,expires=excluded.expires""",
            (sid,pid,json.dumps(context),stamp(now()+timedelta(minutes=15))))
    reset()
    return context.get("patient_confirmation")


def parse(db,msg,at):
    """Consume every constraint. Never silently ignore an unknown qualifier."""
    raw = re.sub(r"\s+"," ",msg.casefold().strip().rstrip(".!"))
    m = re.fullmatch(r"(?:please )?(automatically book|auto book|book|schedule|cancel|reschedule|move|join) (.+)",raw)
    if not m:
        return
    verb,s = m.groups()
    kind = {"schedule":"book","automatically book":"book","auto book":"book","move":"reschedule"}.get(verb,verb)
    if kind=="join" and not re.search(r"wait(?:ing)? ?list",s):
        return
    if kind in ("cancel","reschedule") and "appointment" not in s and "booking" not in s:
        return
    if s in ("appointment","an appointment","my appointment","booking","my booking"):
        return
    goal = {"kind":kind,"delegate":"auto" in verb}
    m = re.search(r"\b(today|tomorrow|\d{1,2}/\d{1,2}/\d{4})\b",s)
    if m:
        token=m[0]
        day = (datetime.strptime(token,"%d/%m/%Y").date() if "/" in token
               else at.date()+timedelta(days=int(token=="tomorrow")))
        if not at.date()<=day<=at.date()+timedelta(days=365):
            raise ValueError
        goal["day"]=str(day)
        s=s[:m.start()]+" "+s[m.end():]
    m = re.search(r"\b(\d{1,2})(?::(\d\d))?\s*(am|pm)\b|\b(\d{1,2}):(\d\d)\b",s)
    if m:
        h,mi,ap,h24,m24=m.groups()
        value = datetime.strptime(f"{h}:{mi or '00'} {ap}","%I:%M %p") if ap else datetime.strptime(h24+":"+m24,"%H:%M")
        goal["time"]=value.strftime("%H:%M")
        s=s[:m.start()]+" "+s[m.end():]
    for period in PERIODS:
        if re.search(r"\b"+period+r"\b",s):
            if "time" in goal or "period" in goal:
                raise ValueError
            goal["period"]=period
            s=re.sub(r"\b"+period+r"\b"," ",s)
    if re.search(r"\bany (?:available )?doctor\b",s):
        goal["delegate"]=True
        s=re.sub(r"\bany (?:available )?doctor\b"," ",s)
    s=re.sub(r"\bdr\.\s*","dr ",s)
    s=re.sub(r"\b(me|my|a|an|the|for|to|at|in|on|with|appointment|booking|wait(?:ing)? ?list|please)\b"," ",s)
    s=" ".join(s.split())
    if s:
        docs = list(db.execute("""SELECT id,department_id FROM doctors WHERE lower(replace(full_name,'.',''))=?
            OR lower(replace(full_name,'.',''))=?""",(s,"dr "+s)))
        if len(docs)==1:
            goal.update(doctor=docs[0][0],department=docs[0][1])
        elif len(docs)>1:
            return text("Several doctors match. Please choose the department and doctor in the booking list.")
        else:
            dep=one(db,"SELECT id FROM departments WHERE lower(name)=?",s)
            specialty=one(db,"SELECT department_id,specialization FROM doctors WHERE lower(specialization)=?",s)
            if dep:
                goal["department"]=dep[0]
            elif specialty:
                goal.update(department=specialty[0],specialty=specialty[1])
            else:
                return
    return goal


def pending_goal(ctx):
    action=PENDING.get(ctx.get("patient_chat_state"))
    if not action:
        return
    if action=="book":
        slot=ctx["patient_selected_slot"]
        doctor=ctx["patient_selected_doctor"]["doctor_id"]
        goal=dict(kind=action,doctor=int(doctor))
    else:
        visit=ctx["patient_selected_appointment"]
        goal=dict(kind=action,visit=int(visit["row_id"]),doctor=int(visit["doctor_id"]),
                  original=[visit["date"],visit["time"][:5]])
        if action=="cancel":
            return goal
        slot=ctx["patient_selected_reschedule_slot"]
    goal.update(day=slot["date"],time=slot["time"][:5],slot=int(slot["slot_id"]))
    return goal


class ChatPlan(ops.Plan):
    def tell(self,role,title,message,person=None):
        # Queue delivery in the same transaction as the visit. No network calls here.
        enqueue(self.db,f"delivery:{self.e['id']}:{role}:{person}","chat_notice",
                dict(role=role,title=title,message=message,person=person,parent=self.e["id"]),
                target="Notifications",correlation=self.e["correlation"],priority=10,at=self.at)

    def reject(self,why):
        self.finish("Conflict",why,"review")
        return text(why)

    def decide(self):
        db,g,at = self.db,self.data,self.at
        kind=g["kind"]
        policy=prefs(db,self.pid)
        dep=g.get("department")
        old=None
        if kind in ("reschedule","cancel"):
            rows=list(db.execute(f"""SELECT * FROM appointments WHERE patient_id=? AND {ACTIVE}
                AND datetime(appointment_date||' '||appointment_time)>? ORDER BY appointment_date,appointment_time""",
                (self.pid,stamp(at))))
            matches=[r for r in rows if (not self.visit or r["id"]==self.visit)
                     and (not dep or dep==r["department_id"]) and (not self.did or self.did==r["doctor_id"])
                     and (not g.get("original") or g["original"]==[r["appointment_date"],r["appointment_time"][:5]])]
            if kind=="cancel":
                matches=[r for r in matches if (not g.get("day") or g["day"]==r["appointment_date"])
                         and (not g.get("time") or g["time"]==r["appointment_time"][:5])
                         and (not g.get("period") or PERIODS[g["period"]][0]<=r["appointment_time"][:5]<=PERIODS[g["period"]][1])]
            if g.get("specialty"):
                matches=[a for a in matches if one(db,"SELECT 1 FROM doctors WHERE id=? AND specialization=?",
                                                   a["doctor_id"],g["specialty"])]
            if not matches:
                return self.reject("No matching upcoming appointment. Check My Appointments.")
            if len(matches)>1:
                from services.appointment_api import table
                self.choices={a["appointment_id"].lower():dict(visit=a["id"],doctor=a["doctor_id"],
                    original=[a["appointment_date"],a["appointment_time"][:5]]) for a in matches}
                self.finish("Clarify","Multiple eligible visits","review")
                return table("Which visit should I "+kind+"? Reply with its reference.",
                    ["Reference","Doctor","Date","Time"],[[a["appointment_id"],a["doctor_name"],
                    a["appointment_date"],a["appointment_time"]] for a in matches])
            old=matches[0]
            self.visit,self.did,dep=old["id"],old["doctor_id"],old["department_id"]
            if one(db,"SELECT 1 FROM appointment_tracking WHERE visit=? AND (attendance='present' OR started IS NOT NULL)",self.visit):
                return self.reject("This visit is already checked in. Contact reception.")
            self.prior=[self.did,stamp(ops.schedule(old))]
            if kind=="cancel":
                db.execute("UPDATE appointments SET status='Cancelled' WHERE id=? AND patient_id=?",(self.visit,self.pid))
                if not one(db,"SELECT 1 FROM appointments WHERE id=? AND status='Cancelled'",self.visit):
                    raise RuntimeError("Cancellation verification failed")
                ref=old["appointment_id"]
                for role,person in (("Patient",self.pid),("Doctor",self.did)):
                    self.tell(role,"Appointment cancelled",ref+" cancelled",person)
                self.finish("Cancelled","Explicit instruction for one owned future visit",outcome="Cancelled")
                return text(f"Your appointment has been cancelled successfully. {ref}",visit=self.visit,updated_dashboard=True)
        if self.did:
            doc=one(db,"SELECT department_id,specialization FROM doctors WHERE id=?",self.did)
            if not doc or (dep and dep!=doc[0]):
                return self.reject("Doctor details changed. Please choose again.")
            dep=doc[0]
        if not dep:
            return self.reject("Please specify the doctor or department.")
        first=datetime.fromisoformat(g["day"]).date() if g.get("day") else at.date()
        last=first if g.get("day") else first+timedelta(days=ops.HORIZON)
        if kind=="join":
            if not policy["waitlist"]:
                return self.reject("Enable waiting-list booking in My Profile Snapshot first.")
            if g.get("time") or g.get("period") or policy["department_id"] not in (None,dep) or (self.did and policy["doctor_id"] not in (None,self.did)):
                return self.reject("Set your allowed days, hours and department in appointment preferences before joining.")
            db.execute("""INSERT OR IGNORE INTO appointment_waitlist(patient_id,department_id,doctor_id,first_day,last_day,created)
                VALUES(?,?,?,?,?,?)""",(self.pid,dep,self.did or policy["doctor_id"],str(first),str(last),stamp(at)))
            row=one(db,"SELECT id,first_day,last_day FROM appointment_waitlist WHERE patient_id=? AND department_id=? AND status='waiting'",self.pid,dep)
            self.finish("Waiting list","Patient request and active permission",outcome=row[0])
            return text(f"Waiting-list entry #{row[0]} · {row[1]} to {row[2]}")
        if g.get("slot") and not one(db,"""SELECT 1 FROM doctor_slots WHERE id=? AND doctor_id=?
            AND slot_date=? AND slot_time=? AND lower(slot_status)='available'""",g["slot"],self.did,g["day"],g["time"]):
            return self.reject("This slot is no longer available. Please select another time.")
        if "slot" in g and g["slot"]==0 and (
            one(db,"""SELECT 1 FROM doctor_slots WHERE doctor_id=? AND slot_date=? AND slot_time=?
                AND lower(slot_status)!='available'""",self.did,g["day"],g["time"])
            or one(db,f"""SELECT 1 FROM appointments WHERE doctor_id=? AND appointment_date=?
                AND appointment_time=? AND {ACTIVE}""",self.did,g["day"],g["time"])
        ):
            return self.reject("This slot is no longer available. Please select another time.")
        if g.get("time") and datetime.fromisoformat(g["day"]+" "+g["time"])<=at:
            return self.reject("That time has passed. Please choose a future slot.")
        if not old and one(db,f"""SELECT 1 FROM appointments WHERE patient_id=? AND department_id=?
            AND appointment_date BETWEEN ? AND ? AND {ACTIVE} AND datetime(appointment_date||' '||appointment_time)>?""",
            self.pid,dep,str(first),str(last),stamp(at)):
            return self.reject("You already have an appointment in this department during that period. Check My Appointments.")
        args=dict(doctor=self.did,exact=g.get("time"),old=old,specialty=g.get("specialty"),
                  period=PERIODS.get(g.get("period")),explicit_move=bool(old))
        def choose(**overrides):
            return ops.pick(db,self.pid,dep,first,last,at,**(args|overrides))
        option=choose()
        alternative=None
        if not option and not g.get("slot"):
            if self.did and policy["reassign"]:
                option=choose(doctor=None,specialty=doc[1])
            if not option and g.get("time"):
                alternative=choose(exact=None)
                if policy["reschedule"]:
                    option=alternative
                    if not option and self.did and policy["reassign"]:
                        option=choose(doctor=None,exact=None,specialty=doc[1])
        if not option and not g.get("slot") and self.did and not alternative:
            alternative=ops.pick(db,self.pid,dep,first,first+timedelta(days=ops.HORIZON),at,
                                 doctor=self.did,old=old,explicit_move=bool(old),period=args["period"])
        if not option:
            msg="That slot is no longer available within the requested hours, shift or preferences."
            if alternative:
                msg+=f" Available instead: {alternative[1]['full_name']} on {alternative[2]:%d/%m/%Y at %I:%M %p}. No change made."
            return self.reject(msg)
        result=self.reserve(option,old=old)
        verb="rescheduled" if old else "booked"
        message=f"Your appointment has been {verb} successfully. {result['reference']} · {option[1]['full_name']} on {option[2]:%d/%m/%Y at %I:%M %p}."
        return text(message,visit=self.visit,action=result['action'],updated_dashboard=True)


def deliver(event):
    """A notification failure cannot roll back a committed booking."""
    try:
        with atomic() as db:
            notices=list(db.execute("""SELECT * FROM appointment_events WHERE correlation=?
                AND kind='chat_notice' AND state='pending' AND attempts=0""",(event["correlation"],)))
            for notice in notices:
                ops.execute(db,notice,now())
            return not one(db,"SELECT 1 FROM appointment_events WHERE correlation=? AND kind='chat_notice' AND state!='done'",event["correlation"])
    except sqlite3.Error:
        LOG.exception("Notification delivery deferred for event %s",event["id"])
        return False


def run_turn(legacy):
    if session.get("role")!="Patient":
        return fail()
    flask_context.patient_dialog=True
    data=request.get_json(silent=True) or {}
    if not isinstance(data,dict):
        return fail("Enter a message.",400)
    msg=data.get("message") or data.get("query")
    if not isinstance(msg,str) or not msg.strip():
        return fail("Enter a message.",400)
    msg=msg.strip()
    if len(msg)>4000:
        return fail("Please shorten the message to 4000 characters.",400)
    low=msg.casefold().rstrip(".!")
    sid=digest(session["sid"])
    key=data.get("request_id") or uuid4().hex
    if not isinstance(key,str) or not re.fullmatch(r"[\w-]{1,96}",key):
        return fail("Invalid request ID.",400)
    fingerprint=hashlib.sha256(msg.encode()).hexdigest()
    reset()
    with atomic() as db:
        owner=one(db,"SELECT id FROM patients WHERE user_id=?",session["user_id"])
        if not owner:
            return fail("Patient profile not found.",403)
        pid=owner[0]
        at=now()
        db.execute("DELETE FROM appointment_dialogs WHERE expires<=?",(stamp(at),))
        row=one(db,"SELECT context FROM appointment_dialogs WHERE sid=? AND patient=?",sid,pid)
        ctx=json.loads(row[0]) if row else {}
        event_key=f"turn:{pid}:{key}"
        prior=one(db,"SELECT * FROM appointment_events WHERE event_key=?",event_key)
        if prior:
            if json.loads(prior["payload"]).get("fingerprint")!=fingerprint:
                return fail("Request ID was already used for a different instruction.",409)
            return jsonify(json.loads(prior["result"]))
        frame=nl.extract(db,msg,at)
        intent=frame["intent"]
        if intent=="EMERGENCY":
            db.execute("DELETE FROM appointment_dialogs WHERE sid=?",(sid,))
            try:
                db.execute("""INSERT INTO emergency_events(patient_id,trigger_text,severity,guidance,created_at)
                    VALUES(?,?,'high',?,?)""",(pid,msg,nl.GUIDANCE,stamp(at)))
                ops.notify(db,"Patient","Emergency alert",nl.GUIDANCE,pid,at)
                ops.notify(db,"Administrator","Emergency alert","Review the emergency event queue immediately.",None,at)
            except sqlite3.Error:
                LOG.exception("Emergency event delivery failed")
            return jsonify(text(nl.GUIDANCE,intent=intent))
        if intent in nl.READ or intent in ("CANCEL_APPOINTMENT","RESCHEDULE_APPOINTMENT","JOIN_WAITLIST"):
            db.execute("DELETE FROM appointment_dialogs WHERE sid=?",(sid,))
            ctx={}
        if intent in ("VIEW_APPOINTMENTS","CHECK_APPOINTMENT_STATUS") or re.fullmatch(r"(?:(?:show|view|check|list)(?: me)?(?: my)? )?(?:my |upcoming )?appointments?(?: status| history)?",low.rstrip("?")) and low!="appointment":
            from services.appointment_api import table
            return jsonify(table("Your appointments",["Reference","Doctor","Department","Date","Time","Status"],
                db.execute("""SELECT appointment_id,doctor_name,department,appointment_date,appointment_time,status
                    FROM appointments WHERE patient_id=? ORDER BY appointment_date DESC,appointment_time DESC LIMIT 60""",(pid,))))
        if re.fullmatch(r"(?:show |view |check )?(?:my )?(?:follow[- ]?up|review) appointments?",low.rstrip("?")):
            from services.appointment_api import table
            return jsonify(table("Your follow-up visits",["Reference","Doctor","Date","Time","Status"],
                db.execute("""SELECT appointment_id,doctor_name,appointment_date,appointment_time,status
                    FROM appointments WHERE patient_id=? AND (lower(visit_type) IN ('followup','follow-up','diagnostic')
                    OR booking_source IN ('agent:followup','agent:diagnostic')) ORDER BY appointment_date DESC LIMIT 50""",(pid,))))
        if intent=="VIEW_WAITLIST" or re.fullmatch(r"(?:show|view|check)(?: my)? wait(?:ing)? ?list(?: status)?",low):
            from services.appointment_api import table
            return jsonify(table("Your waiting list",["ID","Department","From","To","Status"],db.execute("""
                SELECT w.id,d.name,w.first_day,w.last_day,w.status FROM appointment_waitlist w JOIN departments d
                ON d.id=w.department_id WHERE patient_id=? ORDER BY w.id DESC LIMIT 30""",(pid,))))
        guided=None if low in ctx.get("choices",{}) else nl.guide(db,pid,frame,ctx,at,msg)
        if guided:
            response,state,goal=guided
            if response:
                db.execute("""INSERT INTO appointment_dialogs(sid,patient,context,expires) VALUES(?,?,?,?)
                    ON CONFLICT(sid) DO UPDATE SET context=excluded.context,expires=excluded.expires""",
                    (sid,pid,json.dumps(state),stamp(at+timedelta(minutes=15))))
                return jsonify(response)
        elif low in YES or intent=="AFFIRMATIVE":
            if data.get("confirmation") and data["confirmation"]!=ctx.get("patient_confirmation"):
                return jsonify(text("That confirmation is outdated. Please check the latest appointment details."))
            goal=pending_goal(ctx)
            if not goal:
                return jsonify(text("There is no active confirmation. It may have expired or already completed. Check My Appointments."))
        elif low in ctx.get("choices",{}):
            goal=ctx["goal"] | ctx["choices"][low]
        else:
            if re.match(r"^(book|schedule|cancel|move|reschedule|join|auto book|automatically book) ",low):
                db.execute("DELETE FROM appointment_dialogs WHERE sid=?",(sid,))
            try:
                goal=parse(db,msg,at)
            except ValueError:
                return jsonify(text("Please give a valid future date and time, for example tomorrow at 10 AM."))
        if goal and "reply" in goal:
            return jsonify(goal)
        if goal and goal["kind"]=="book" and not goal.get("doctor") and not goal.get("delegate") and not (prefs(db,pid)["select_doctor"] or prefs(db,pid)["doctor_id"]):
            if goal.get("department") and (goal.get("day") or goal.get("period")):
                return jsonify(text("Please name your doctor or say ‘with any available doctor’ in your booking request."))
            goal=None
        if goal and goal["kind"]=="reschedule" and not goal.get("day"):
            return jsonify(text("Which date should I move the appointment to? Include the department or doctor and new date."))
        if goal and goal.get("time") and not goal.get("day"):
            return jsonify(text("Please include the appointment date with that time."))
        if goal and goal["kind"]=="book" and not goal.get("department") and not goal.get("doctor"):
            preferred=prefs(db,pid)["department_id"]
            if not preferred:
                return jsonify(text("Which department or doctor should I book?"))
            goal["department"]=preferred
        if goal:
            if session.get("selected_family_member_id"):
                return jsonify(text("Select your own patient profile before changing appointments."))
            goal.update(patient=pid,fingerprint=fingerprint)
            goal["authorized_action"]=goal["kind"]
            goal["intent"]="CONFIRM_ACTION" if intent=="AFFIRMATIVE" else intent
            event=enqueue(db,event_key,"chat_"+goal["kind"],goal,"Patient",at=at)
            plan=ChatPlan(db,event,at)
            result=plan.decide()
            context=json.dumps(dict(choices=plan.choices,goal=goal)) if hasattr(plan,"choices") else "{}"
            state="done" if result.get("visit") or goal["kind"]=="join" else "review"
            db.execute("UPDATE appointment_events SET state=?,result=? WHERE id=?",(state,json.dumps(result),event["id"]))
            db.execute("""INSERT INTO appointment_dialogs VALUES(?,?,?,?,?)
                ON CONFLICT(sid) DO UPDATE SET context=excluded.context,last_event=excluded.last_event,expires=excluded.expires""",
                (sid,pid,context,stamp(at+timedelta(minutes=15)),event["id"]))
    if goal:
        if not deliver(event):
            result["reply"]+=" Notification pending. Delivery will retry separately."
            result["message"]=result["response"]=result["reply"]
        return jsonify(result)
    if not re.match(r"^(?:show|view|check|find|search|book|schedule|move|reschedule|cancel) .+",low):
        session.update({k:ctx[k] for k in FIELDS if k in ctx})
    if intent=="GENERAL_QUERY" and not ctx and not re.search(
            r"\b(?:agent|departments?|profile|preferences|reminders?|my bookings|medicine|beds?|help|history|follow|reports?|slots?|doctor|cancel|move|reschedule|join|appointments|lab|prescription|notification|remove|delete|download)\b",low):
        return jsonify(text(nl.suggestion(msg) or "Which symptom or department should I check? You can also ask to view or book an appointment."))
    result=legacy()
    confirmation=persist(sid,pid)
    if confirmation and getattr(result,"is_json",False):
        return jsonify(result.get_json() | dict(confirmation=confirmation))
    return result


def route(legacy):
    try:
        return run_turn(legacy)
    except sqlite3.IntegrityError:
        LOG.exception("Appointment constraint rejected")
        return fail("This slot is no longer available. Check your appointments before choosing another.",409)
    except sqlite3.Error as exc:
        LOG.exception("Appointment database error")
        if "hsas_valid" in str(exc):
            return fail("The server needs a scheduling update. No booking was created. Contact reception.",503)
        return fail("The database is busy or unavailable. Retry the same message to check its status.",503)
    finally:
        reset()

