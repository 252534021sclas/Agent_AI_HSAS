"""No live data is copied. Only table definitions are read from the existing schema."""
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta, datetime
from pathlib import Path
from unittest.mock import patch

os.environ.pop("GEMINI_API_KEY",None)
os.environ["HSAS_DISABLE_EMAIL"]="1"
from database import db_setup
from agents import appointment_ops as ops
from agents.appointment_policy import now,stamp,one,atomic,enqueue,eligible,migrate
from services.appointment_api import book,update,clinical,handle


class Hospital(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with closing(sqlite3.connect("file:"+str(db_setup.DB_PATH)+"?mode=ro",uri=True)) as source:
            cls.schema = ";\n".join(r[0] for r in source.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT GLOB 'appointment_*'"))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = str(Path(temp.name)/"synthetic.db")
        swap = patch.object(db_setup,"DB_PATH",path)
        swap.start()
        self.addCleanup(swap.stop)
        db = self.db = db_setup.get_db_connection()
        self.addCleanup(db.close)
        db.executescript(self.schema)
        self.day = str(now().date()+timedelta(days=2))
        self.at = datetime.fromisoformat(self.day+" 09:00")
        db.execute("INSERT INTO departments(id,name,department_code) VALUES(1,'Cardiology','CARD')")
        for i,role in enumerate(["Doctor","Doctor","Patient","Patient","Patient","Administrator"],1):
            self.add("users",i,username=f"user{i}",password="test-only-password",role=role)
            if i<=2:
                self.add("doctors",i,user_id=i,department_id=1,department="Cardiology",specialization="Cardiology",
                         shift_start="09:00",shift_end="18:00",availability_status="Available")
            elif i<=5:
                self.add("patients",i,user_id=i,assigned_doctor_id=1,assigned_department_id=1)
        db.commit()
        migrate(db)
        migrate(db)
        self.doc = one(db,"SELECT * FROM doctors WHERE id=1")

    def add(self,table,i,**data):
        fields = {r[1]:f"{table}{i}" if r[2]=="TEXT" else i for r in self.db.execute("PRAGMA table_info("+table+")") if r[3] and r[4] is None}
        fields.update(id=i,**data)
        self.db.execute(f"INSERT INTO {table}("+",".join(fields)+") VALUES("+",".join("?"*len(fields))+")",list(fields.values()))

    def request(self,pid=3,**kw):
        data = dict(department=1,delegate=True,day=self.day)
        return book(self.db,pid,data|kw)

    def seed(self,pid=3,t="09:00"):
        res = self.request(pid,doctor=1,time=t)
        self.assertEqual(res["status"],"done",res)
        return res["visit"]

    def tick(self,at=None):
        self.db.commit()
        ops.tick(at or now())

    def scalar(self,sql):
        return one(self.db,sql)[0]

    def test01_allocate(self):
        r = self.request()
        self.assertEqual(r["status"],"done")
        self.assertEqual(self.scalar("SELECT count(*) FROM notifications"),2)
        self.assertIn("load",r["reason"])

    def test02_leave(self):
        self.seed()
        update(self.db,3,dict(reassign=True))
        self.db.execute("UPDATE doctors SET availability_status='On Leave' WHERE id=1")
        self.tick()
        self.assertEqual(tuple(one(self.db,"SELECT doctor_id,status,appointment_time FROM appointments")),(2,"Rescheduled","09:00"))

    def release(self):
        self.seed()
        for i in (4,5):
            update(self.db,i,dict(waitlist=True))
            self.db.execute("INSERT INTO appointment_waitlist(patient_id,department_id,first_day,last_day,created) VALUES(?,1,?,?,?)",(i,self.day,self.day,stamp(now())))
        clinical(self.db,self.doc,dict(kind="priority",record=2))
        self.db.execute("UPDATE appointments SET status='Cancelled'")

    def test03_waitlist_without_chat(self):
        self.release()
        self.db.commit()
        stop = threading.Event()
        with patch.object(stop,"wait",side_effect=lambda x:stop.set()):
            ops.serve(stop)
        self.tick()
        self.assertEqual(tuple(one(self.db,"SELECT patient_id,appointment_time FROM appointments WHERE status='Booked'")),(5,"09:00"))
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),2)
        self.assertEqual(self.scalar("SELECT count(*) FROM appointment_waitlist WHERE status='allocated'"),1)

    def test04_workload(self):
        self.seed()
        self.request(4)
        self.assertEqual(self.scalar("SELECT doctor_id FROM appointments WHERE patient_id=4"),2)
        with patch("agents.appointment_policy.CAP",1):
            self.assertIsNone(eligible(self.db,5,1,self.day,"14:00"))

    def test05_reminders(self):
        self.seed()
        for hours in (24,23,1,0.5):
            self.tick(self.at-timedelta(hours=hours))
        self.assertEqual(self.scalar("SELECT count(*) FROM notifications WHERE title='Appointment reminder'"),2)

    def test06_missed(self):
        visit = self.seed()
        update(self.db,3,dict(missed=True))
        self.db.execute("UPDATE appointment_tracking SET attendance='absent-ready'")
        self.tick(self.at+timedelta(minutes=25))
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments WHERE status='No-Show'"),1)
        self.assertEqual(self.scalar("SELECT max(parent) FROM appointment_tracking"),visit)
        self.db.execute("UPDATE appointment_tracking SET attendance='absent-ready' WHERE parent IS NOT NULL")
        self.tick(self.at+timedelta(hours=2))
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),2)

    def test07_concurrent(self):
        barrier = threading.Barrier(2)
        def reserve(pid):
            barrier.wait()
            with atomic() as db:
                return book(db,pid,dict(doctor=1,department=1,day=self.day,time="10:00"))["status"]
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(reserve,[3,4])),["done","review"])
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),1)
        winner = self.scalar("SELECT patient_id FROM appointments")
        self.assertFalse(eligible(self.db,winner,2,self.day,"10:00"))
        self.assertEqual(self.request(5,doctor=1,time="10:00",flexible=True)["status"],"done")

    def test08_followup(self):
        update(self.db,3,dict(followup=True))
        self.add("consultations",1,doctor_id=1,patient_id=3,follow_up_date=self.day,consultation_status="completed")
        self.tick()
        self.assertEqual(self.scalar("SELECT appointment_date FROM appointments"),self.day)
        self.assertEqual(self.scalar("SELECT record FROM appointment_links"),1)

    def test09_urgent(self):
        update(self.db,3,dict(urgent=True))
        self.add("consultations",1,doctor_id=1,patient_id=3)
        self.add("doctor_slots",1,doctor_id=1,slot_date=self.day,slot_time="09:00",slot_status="Urgent")
        self.assertFalse(eligible(self.db,3,1,self.day,"09:00"))
        clinical(self.db,self.doc,dict(kind="urgent",record=1,department=1))
        self.tick(self.at-timedelta(hours=1))
        self.assertEqual(self.scalar("SELECT booking_source FROM appointments"),"agent:urgent")

    def test10_delay(self):
        self.seed()
        self.seed(4,"09:30")
        self.db.execute("UPDATE appointment_tracking SET started=? WHERE visit=1",(stamp(self.at),))
        self.db.execute("UPDATE appointment_tracking SET attendance='absent-ready' WHERE visit=2")
        self.tick(self.at+timedelta(minutes=40))
        self.assertTrue(self.scalar("SELECT estimate FROM appointment_tracking WHERE visit=2"))
        self.tick(self.at+timedelta(hours=1))
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments WHERE status='No-Show'"),0)

    def test11_diagnostic(self):
        self.add("lab_test_requests",1,doctor_id=1,patient_id=3,result_status="Ready")
        self.add("lab_reports",1,lab_test_request_id=1,report_status="ready")
        update(self.db,3,dict(followup=True))
        self.tick()
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),0)
        for _ in range(2):
            clinical(self.db,self.doc,dict(kind="diagnostic",record=1))
        self.tick()
        self.assertEqual(self.scalar("SELECT count(*) FROM appointment_links WHERE source='Diagnostic'"),1)

    def test12_forecast(self):
        for i in range(25):
            self.add("appointments",i+1,patient_id=3,doctor_id=1,department_id=1,status="Completed",
                     appointment_date=str(now().date()-timedelta(days=i+1)),appointment_time="14:00")
        self.tick()
        self.assertEqual(json.loads(self.scalar("SELECT evidence FROM appointment_predictions"))["records"],25)

    def test13_expiry(self):
        self.add("doctor_slots",1,doctor_id=1,slot_date="2020-01-01",slot_time="12:00")
        self.tick()
        self.assertEqual(self.scalar("SELECT slot_status FROM doctor_slots"),"Expired")
        self.assertIsNone(eligible(self.db,3,1,"2020-01-01","12:00"))
        self.assertFalse(self.scalar("SELECT count(*) FROM appointment_predictions"))

    def test14_night(self):
        self.db.execute("UPDATE doctors SET shift_start='20:00',shift_end='06:00'")
        self.assertTrue(eligible(self.db,3,1,self.day,"01:00"))
        self.assertFalse(eligible(self.db,3,1,self.day,"06:00"))
        self.tick(self.at)
        self.tick(self.at+timedelta(hours=12))
        self.assertEqual(self.scalar("SELECT count(*) FROM appointment_decisions WHERE scenario='shift'"),2)

    def test15_inpatient(self):
        update(self.db,3,dict(inpatient=True))
        self.add("patient_flow_entries",1,doctor_id=1,patient_id=3,current_status="Admitted")
        clinical(self.db,self.doc,dict(kind="inpatient",record=1,department=1))
        self.tick()
        self.assertEqual(self.scalar("SELECT count(*) FROM flow_alerts"),1)
        self.assertEqual(self.scalar("SELECT status FROM appointment_links"),"Booked")

    def test16_restart_and_retries(self):
        self.release()
        self.db.commit()
        ops.prepare()
        original = ops.Plan.reserve
        def fail_after_write(plan,*args,**kwargs):
            original(plan,*args,**kwargs)
            raise RuntimeError("synthetic fault")
        with patch.object(ops.Plan,"reserve",fail_after_write):
            self.tick()
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),1)
        self.assertEqual(self.scalar("SELECT max(attempts) FROM appointment_events"),1)
        self.tick(now()+timedelta(seconds=ops.RETRY+1))
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),2)

    def test17_revocation(self):
        self.release()
        update(self.db,5,dict(waitlist=False))
        update(self.db,4,dict(start="11:00"))
        self.tick()
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),1)
        with self.assertRaises(PermissionError):
            clinical(self.db,self.doc,dict(kind="urgent",record=999,department=1))
        with self.assertRaises(ValueError):
            update(self.db,3,dict(reassign="yes"))

    def test18_no_consent(self):
        self.seed()
        self.db.execute("UPDATE doctors SET availability_status='On Leave'")
        self.tick()
        self.assertEqual(self.scalar("SELECT status FROM appointments"),"Booked")
        self.assertEqual(self.scalar("SELECT count(*) FROM appointment_events WHERE state='review'"),1)

    def test19_duplicate(self):
        self.assertEqual(self.request(key="same"),self.request(key="same"))
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),1)
        self.assertEqual(self.scalar("SELECT count(*) FROM appointment_decisions"),1)

    def test20_no_obsolete_reminders(self):
        self.seed()
        update(self.db,3,dict(reminders=False))
        self.tick(self.at-timedelta(hours=23))
        self.db.execute("UPDATE appointments SET status='Cancelled'")
        self.tick(self.at-timedelta(minutes=45))
        self.assertEqual(self.scalar("SELECT count(*) FROM notifications WHERE title='Appointment reminder'"),0)


    def test21_shared_api(self):
        from app import app
        web,phone,admin = app.test_client(),app.test_client(),app.test_client()
        credentials=dict(username="user3",password="test-only-password",role="Patient")
        self.assertEqual(web.post("/login",json=credentials).status_code,200)
        token=phone.post("/api/v1/login",json=credentials).json["token"]
        headers={"Authorization":"Bearer "+token}
        prefix="/api/appointments/agent/"
        self.assertEqual(phone.get(prefix+"activity",headers=headers).status_code,403)
        self.assertEqual(phone.post(prefix+"clinical",headers=headers,json=dict(kind="urgent",record=1)).status_code,403)
        self.assertTrue(phone.put(prefix+"preferences",headers=headers,json={"select_doctor":True}).json["success"])
        self.assertTrue(web.get(prefix+"preferences").json["preferences"]["select_doctor"])
        result=web.post("/chat/patient",json={"message":"book an appointment in Cardiology tomorrow"})
        self.assertIn("Automatically booked",str(result.json))
        self.assertEqual(len(phone.get("/api/appointments",headers=headers).json),1)
        self.assertEqual(self.scalar("SELECT count(*) FROM notifications WHERE audience_role='Patient'"),1)
        self.assertEqual(self.scalar("SELECT count(*) FROM notifications WHERE audience_role='Doctor'"),1)
        self.assertEqual(admin.post("/login",json=credentials|dict(username="user6",role="Administrator")).status_code,200)
        self.assertTrue(admin.get(prefix+"activity").json["activity"])
        other = app.test_client()
        other.post("/login",json=credentials|dict(username="user4"))
        reply=other.post("/chat/patient",json={"message":"Why was this doctor selected?"})
        self.assertEqual(reply.json["table"]["rows"],[])
        self.assertEqual(other.get("/api/appointments").json,[])

    def test22_real_restart(self):
        import subprocess,sys
        self.release()
        self.db.commit()
        code = "from database import db_setup;import sys;db_setup.DB_PATH=sys.argv[1];from agents.appointment_ops import prepare,tick;prepare();tick()"
        for _ in range(2):
            subprocess.run([sys.executable,"-c",code,str(db_setup.DB_PATH)],check=True,timeout=30)
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments WHERE status='Booked'"),1)

    def test23_inventory(self):
        update(self.db,3,dict(inpatient=True))
        self.add("patient_flow_entries",1,doctor_id=1,patient_id=3,current_status="Admitted")
        clinical(self.db,self.doc,dict(kind="inpatient",record=1,department=1,item=9999))
        self.tick()
        item = one(self.db,"SELECT state,payload FROM appointment_events WHERE target='Inventory'")
        self.assertEqual(item[0],"done")
        self.assertNotIn("patient",item[1])
        self.assertEqual(self.scalar("SELECT count(*) FROM notifications WHERE title='Consultation equipment review'"),1)

    def test24_legacy_trigger(self):
        self.seed()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE appointments SET appointment_time='22:30'")
        self.assertEqual(self.scalar("SELECT appointment_time FROM appointments"),"09:00")
        self.assertEqual(list(self.db.execute("PRAGMA foreign_key_check")),[])

    def test25_protected_checkin(self):
        self.seed()
        self.db.execute("UPDATE appointment_tracking SET attendance='absent-ready'")
        self.add("patient_flow_entries",1,patient_id=3,appointment_id=1)
        self.tick(self.at+timedelta(hours=1))
        self.assertEqual(self.scalar("SELECT status FROM appointments"),"Booked")
    def test26_silence_is_not_absence(self):
        self.seed()
        self.tick(self.at-timedelta(minutes=5))
        self.tick(self.at+timedelta(minutes=25))
        self.assertEqual(self.scalar("SELECT status FROM appointments"),"Booked")
        self.assertEqual(self.scalar("SELECT count(*) FROM appointment_events WHERE kind='attendance' AND state='review'"),1)

    def test27_standby_scheduler(self):
        def cycle():
            stop=threading.Event()
            with patch.object(stop,"wait",side_effect=lambda x:stop.set()):
                ops.serve(stop)
        with patch.object(ops,"tick",wraps=ops.tick) as called:
            cycle()
            cycle()
            self.assertEqual(called.call_count,1)
            self.db.execute("UPDATE appointment_clock SET due='2000-01-01' WHERE task='leader'")
            self.db.commit()
            cycle()
            self.assertEqual(called.call_count,2)

    def test28_repeat_failures_escalate(self):
        enqueue(self.db,"test-only","unknown",{})
        for i in range(5):
            self.tick(now()+timedelta(seconds=(ops.RETRY+1)*i))
        self.assertEqual(tuple(one(self.db,"SELECT attempts,state FROM appointment_events WHERE kind='unknown'")),(4,"failed"))
        self.assertEqual(self.scalar("SELECT count(*) FROM notifications WHERE title='Agent task failed'"),1)

    def test29_urgent_no_authority(self):
        self.add("consultations",1,doctor_id=1,patient_id=3)
        clinical(self.db,self.doc,dict(kind="urgent",record=1,department=1))
        self.tick()
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),0)
        self.assertEqual(self.scalar("SELECT count(*) FROM notifications WHERE title='Urgent scheduling review' AND audience_role='Administrator'"),1)

    def test30_preferences_and_specialty(self):
        update(self.db,3,dict(doctor_id=2,start="12:00",end="13:00",days=[self.at.isoweekday()]))
        self.assertEqual(self.request(3,specialty="Cardiology")["status"],"done")
        self.assertEqual(tuple(one(self.db,"SELECT doctor_id,appointment_time FROM appointments")),(2,"12:00"))
        with self.assertRaises(ValueError):
            self.request(4,specialty="Unknown")
        with self.assertRaises(ValueError):
            self.request(4,unrecognized_constraint=1)


if __name__=="__main__":
    unittest.main(verbosity=2)

