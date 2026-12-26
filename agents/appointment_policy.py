"""Shared scheduling policy for manual, chatbot and autonomous bookings."""
import json
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from uuid import uuid4

IST = timezone(timedelta(hours=5, minutes=30), "Asia/Kolkata")
CAP = max(1, int(os.getenv("HSAS_DAILY_CAPACITY", "17")))
STEP = max(5, int(os.getenv("HSAS_SLOT_MINUTES", "30")))
ACTIVE = "lower(status) in ('booked','scheduled','rescheduled','approved','pending','confirmed')"
FLAGS = ("select_doctor","reassign","reschedule","waitlist","missed","followup","urgent","inpatient","reminders")
DEFAULTS = dict.fromkeys(FLAGS, False) | dict(reminders=True, department_id=None, doctor_id=None,
                                           days=[], start="00:00", end="23:59")


def now():
    return datetime.now(IST).replace(tzinfo=None, microsecond=0)


def stamp(dt):
    return dt.isoformat(" ", timespec="seconds")


def one(db, sql, *args):
    return db.execute(sql, args).fetchone()


@contextmanager
def atomic():
    from database.db_setup import get_db_connection
    with closing(get_db_connection()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        yield db


def prefs(db, pid):
    row = one(db, "SELECT settings FROM appointment_preferences WHERE patient_id=?", pid)
    return DEFAULTS | (json.loads(row[0]) if row else {})


def shift(db,doc,day,clock,*,monitor=False):
    try:
        return _shift(db,doc,day,clock,monitor)
    except (ValueError,TypeError,OverflowError):
        return None


def _shift(db, doc, day, clock, monitor):
    """Match the start day of a shift, including its post-midnight portion."""
    if not doc or str(doc["availability_status"]).lower() not in ("available","active"):
        return
    if doc["user_id"] and not one(db, "SELECT 1 FROM users WHERE id=? AND is_active=1 AND role='Doctor'", doc["user_id"]):
        return
    moment = datetime.fromisoformat(day+" "+clock)
    rows = db.execute("SELECT * FROM doctor_availability WHERE doctor_id=?", (doc["id"],)).fetchall()
    for offset in (0,1):
        startday = moment.date()-timedelta(days=offset)
        def window(start, end):
            a = datetime.fromisoformat(str(startday)+" "+start)
            b = datetime.fromisoformat(str(startday)+" "+end)
            return a, b if b > a else b+timedelta(days=1)
        a,b = window(doc["shift_start"], doc["shift_end"])
        limit, minutes = CAP, STEP
        if rows:
            row = next((r for r in rows if r["available_day"] == startday.strftime("%A")), None)
            if not row or row["leave_status"]:
                continue
            x,y = window(row["start_time"],row["end_time"])
            a,b = max(a,x), min(b,y)
            limit = min(limit, int(row["consultation_limit"]))
            minutes = int(row["slot_duration_minutes"])
        if minutes > 0 and limit > 0 and a <= moment and moment < b and (monitor or moment+timedelta(minutes=minutes) <= b):
            return a,minutes,limit


def eligible(db, pid, did, day, clock, exclude=0, urgent=False, at=None):
    if not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d", f"{day} {clock}"):
        return
    dt = datetime.fromisoformat(day+" "+clock)
    if dt <= (at or now()):
        return
    doc = one(db,"SELECT * FROM doctors WHERE id=?",did)
    work = shift(db,doc,day,clock)
    if not work:
        return
    start,minutes,limit = work
    slot = one(db,"SELECT slot_status FROM doctor_slots WHERE doctor_id=? AND slot_date=? AND slot_time=?",did,day,clock)
    if slot:
        if slot[0].lower() not in (("available","urgent") if urgent else ("available",)):
            return
    elif (dt-start).total_seconds() % (minutes*60):
        return
    load = 0
    rows = db.execute("""SELECT id,doctor_id,appointment_date,appointment_time FROM appointments
        WHERE (doctor_id=? OR patient_id=?) AND appointment_date BETWEEN date(?,'-1 day') AND date(?,'+1 day')
        AND lower(status) NOT IN ('cancelled','no-show') AND id<>?""",(did,pid,day,day,exclude))
    for visit in rows:
        old = datetime.fromisoformat(visit["appointment_date"]+" "+visit["appointment_time"])
        if visit["doctor_id"]==doc["id"] and visit["appointment_date"]==day:
            load += 1
        if abs((old-dt).total_seconds()) < 86400:
            duration = one(db,"SELECT max(slot_duration_minutes) FROM doctor_availability WHERE doctor_id=?",
                           visit["doctor_id"])[0] or STEP
            if old < dt+timedelta(minutes=minutes) and old+timedelta(minutes=duration)>dt:
                return
    if load < limit:
        return load,limit,minutes


def register(db):
    # Triggers cover all existing writers, including legacy Flask handlers.
    def validate(pid,did,day,clock,exclude,source):
        try:
            return int(bool(eligible(db,pid,did,day,clock,exclude,source=="agent:urgent")))
        except (ValueError, TypeError, OverflowError):
            return 0
    db.create_function("hsas_valid",6,validate)


def migrate(db):
    """Replace the legacy unconditional UNIQUE with an active-slot index atomically."""
    if one(db,"SELECT 1 FROM sqlite_master WHERE name='appointment_ops_v1'"):
        return
    db.execute("PRAGMA foreign_keys=OFF")
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            if one(db,"SELECT 1 FROM sqlite_master WHERE name='appointment_ops_v1'"):
                return
            before = set(map(tuple,db.execute("PRAGMA foreign_key_check")))
            ddl = one(db,"SELECT sql FROM sqlite_master WHERE type='table' AND name='appointments'")[0]
            new = re.sub(r"UNIQUE\s*\(\s*doctor_id,\s*appointment_date,\s*appointment_time\s*\),", "", ddl, flags=re.I)
            if new!=ddl:
                indices = list(db.execute("SELECT sql FROM sqlite_master WHERE tbl_name='appointments' AND type IN ('index','trigger') AND sql IS NOT NULL"))
                db.execute(new.replace("appointments","appointments_migrating",1))
                db.execute("INSERT INTO appointments_migrating SELECT * FROM appointments")
                if one(db,"SELECT * FROM appointments EXCEPT SELECT * FROM appointments_migrating"):
                    raise RuntimeError("Appointment migration mismatch")
                db.execute("DROP TABLE appointments")
                db.execute("ALTER TABLE appointments_migrating RENAME TO appointments")
                for sql, in indices:
                    db.execute(sql)
            from pathlib import Path
            script = Path(__file__).with_name("appointment_ops.sql").read_text("utf8")
            statement = ""
            for line in script.splitlines(True):
                statement += line
                if sqlite3.complete_statement(statement):
                    db.execute(statement)
                    statement = ""
            if statement.strip() or set(map(tuple,db.execute("PRAGMA foreign_key_check")))-before:
                raise RuntimeError("Invalid migration or new foreign key violation")
    finally:
        db.execute("PRAGMA foreign_keys=ON")


def enqueue(db,key,kind,data,source="Appointment",target="Appointment",correlation=None,priority=0,at=None):
    db.execute("""INSERT INTO appointment_events(event_key,kind,payload,source,target,correlation,priority,created)
        VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(event_key) DO NOTHING""",
        (key,kind,json.dumps(data,sort_keys=True),source,target,correlation or uuid4().hex,priority,stamp(at or now())))
    return one(db,"SELECT * FROM appointment_events WHERE event_key=?",key)


def notify(db, role, title, body, person=None, at=None):
    pid = person if role=="Patient" else None
    did = person if role=="Doctor" else None
    where = {"Patient":"id IN (SELECT user_id FROM patients WHERE id=?)",
             "Doctor":"id IN (SELECT user_id FROM doctors WHERE id=?)"}.get(role, "? IS NULL")
    ids = list(db.execute(f"SELECT id FROM users WHERE role=? AND is_active=1 AND {where}",(role,person)))
    for uid, in ids:
        db.execute("""INSERT INTO notifications(patient_id,doctor_id,user_id,audience_role,category,title,message,is_read,created_at)
            VALUES(?,?,?,?,'appointment',?,?,0,?)""",(pid,did,uid,role,title,body,stamp(at or now())))
    return len(ids)

