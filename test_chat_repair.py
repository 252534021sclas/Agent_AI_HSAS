"""Regression checks using schema-only synthetic fixtures. Never write to the hospital database."""
import sqlite3
import unittest
from unittest.mock import patch
from datetime import datetime,timedelta
import test_autonomy as fixtures
from agents import appointment_ops as ops


class Chat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.Hospital.setUpClass()
        cls.schema=fixtures.Hospital.schema

    add=fixtures.Hospital.add
    scalar=fixtures.Hospital.scalar

    def setUp(self):
        fixtures.Hospital.setUp(self)
        self.db.execute("UPDATE doctors SET full_name='Dr. Sneha Sharma',name='Dr. Sneha Sharma' WHERE id=1")
        self.add('doctor_slots',1,doctor_id=1,slot_date='2026-12-25',slot_time='10:00',slot_status='Available')
        self.db.commit()
        import app
        self.app=app
        app.prepare_appointments()
        class Clock(datetime):
            @classmethod
            def now(cls,tz=None):
                return cls(2026,12,24,21,0,tzinfo=tz)
        for name in ['app.datetime','agents.appointment_policy.datetime']:
            mocked=patch(name,Clock)
            mocked.start()
            self.addCleanup(mocked.stop)
        self.client=self.login(3)

    def login(self,uid):
        c=self.app.app.test_client()
        r=c.post("/login",json=dict(username="user"+str(uid),role="Patient",password="test-only-password"))
        self.assertEqual(r.status_code,200)
        return c

    def talk(self,msg,key=None,client=None):
        response=(client or self.client).post("/chat/patient",json=dict(message=msg,request_id=key))
        self.assertEqual(response.status_code,200,response.json)
        return response.json

    def confirm(self):
        self.talk("Book an appointment")
        rows=self.talk("Cardiology")["table"]["rows"]
        idx=next(r[0] for r in rows if 'Sneha' in str(r))
        self.talk(str(idx))
        result=self.talk('1')
        self.assertIn("Confirm booking with Dr. Sneha Sharma on 25/12/2026 at 10:00 AM",result["reply"])

    def test_confirmation(self):
        self.confirm()
        self.assertIn("no active confirmation",self.talk("yes",client=self.login(4))["reply"])
        r=self.talk("YES","unique")
        self.assertIn("booked successfully",r["reply"])
        self.assertEqual(self.talk("YES","unique")["visit"],r["visit"])
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),1)
        self.assertEqual(self.scalar("SELECT count(*) FROM notifications"),2)
        self.assertEqual(self.scalar("SELECT slot_status FROM doctor_slots WHERE id=1"),"Booked")
        self.assertIn("no active confirmation",self.talk("yes")["reply"])

    def test_expiry(self):
        self.confirm()
        self.db.execute("UPDATE appointment_dialogs SET expires='2026-12-24 20:59:59'")
        self.db.commit()
        self.assertIn("expired",self.talk("confirm")["reply"])
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),0)
        self.client.get('/logout')
        self.assertEqual(self.client.post("/chat/patient",json={"message":"yes"}).status_code,401)

    def test_confirmation_slot_changed(self):
        self.confirm()
        self.db.execute("UPDATE doctor_slots SET slot_time='10:30' WHERE id=1")
        self.db.commit()
        self.assertIn("no longer available",self.talk("Yes")["reply"])

    def test_prompt_sequence(self):
        a=self.talk("Book an appointment with Dr. Sneha Sharma tomorrow at 10 AM.")
        self.assertIn("booked successfully",a["reply"])
        self.assertEqual(self.scalar("SELECT appointment_time FROM appointments"),"10:00")
        self.talk("Cancel my appointment with Dr. Sneha Sharma tomorrow.")
        self.assertEqual(self.scalar("SELECT status FROM appointments"),"Cancelled")
        self.assertEqual(self.scalar("SELECT slot_status FROM doctor_slots WHERE id=1"),"Available")
        b=self.talk("Book a cardiology appointment tomorrow morning with any available doctor.")
        self.assertIn("booked successfully",b["reply"])
        self.assertLess(self.scalar("SELECT appointment_time FROM appointments WHERE status='Booked'"),"12:00")
        c=self.talk("Reschedule my cardiology appointment to tomorrow afternoon.")
        self.assertIn("rescheduled successfully",c["reply"])
        self.assertGreaterEqual(self.scalar("SELECT appointment_time FROM appointments WHERE status='Rescheduled'"),"12:00")
        self.assertEqual(self.scalar("SELECT count(*) FROM appointment_events WHERE kind='SLOT_AVAILABLE'"),2)

    def test_refuse_alternative_without_consent(self):
        self.db.execute("UPDATE doctor_slots SET slot_status='Unavailable' WHERE id=1")
        self.db.commit()
        msg="Book an appointment with Dr. Sneha Sharma tomorrow at 10 AM."
        self.assertIn("Available instead",self.talk(msg)["reply"])
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),0)
        self.client.put('/api/appointments/agent/preferences',json={'reschedule':True})
        self.assertIn("booked successfully",self.talk(msg)["reply"])

    def test_read_only(self):
        for msg in ["Which doctors are available?","Show my appointments","Check my appointment status","Show my waiting list","Show follow-up appointments"]:
            r=self.talk(msg)
            self.assertTrue(r["table"]["columns"],msg)
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),0)

    def test_notification_recovery(self):
        self.confirm()
        with patch.object(ops,"notify",side_effect=sqlite3.OperationalError("synthetic outage")):
            self.assertIn("Notification pending",self.talk("confirm")["reply"])
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),1)
        self.assertEqual(self.scalar("SELECT count(*) FROM notifications"),0)
        ops.tick(datetime(2026,12,24,21,10))
        self.assertEqual(self.scalar("SELECT count(*) FROM notifications WHERE title LIKE 'Automatically booked%'"),2)

    def test_gemini_timeout(self):
        self.confirm()
        with patch("utils.gemini_chatbot._client",object()),patch("utils.gemini_chatbot._generate_text",side_effect=TimeoutError) as generate:
            from services.appointment_api import report_intent
            with self.assertLogs("services.appointment_api",level="WARNING"):
                self.assertEqual(report_intent("appointment agent summary"),"appointment agent summary")
            self.assertIn("booked successfully",self.talk("yes please")["reply"])
            self.assertEqual(generate.call_count,1)

    def test_ambiguous_change(self):
        for day in ("25","26"):
            self.talk(f"Book an appointment with Dr. Sneha Sharma {day}/12/2026 at 10 AM")
        r=self.talk("Reschedule my cardiology appointment to tomorrow afternoon")
        self.assertEqual(len(r["table"]["rows"]),2)
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments WHERE status='Rescheduled'"),0)
        chosen=r["table"]["rows"][0][0]
        self.assertIn("rescheduled successfully",self.talk(chosen)["reply"])
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments WHERE status='Rescheduled'"),1)

    def test_mismatched_confirmation(self):
        self.confirm()
        response=self.client.post('/chat/patient',json={'message':'yes','confirmation':'older-turn'})
        self.assertIn("outdated",response.json["reply"])
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),0)

    def test_unauthorized_cancellation(self):
        self.talk("Book an appointment with Dr. Sneha Sharma tomorrow at 10 AM")
        other=self.login(4)
        result=self.talk("Cancel my appointment with Dr. Sneha Sharma tomorrow",client=other)
        self.assertIn("No matching",result["reply"])
        self.assertEqual(self.scalar("SELECT status FROM appointments"),"Booked")

    def test_waitlist(self):
        self.client.put('/api/appointments/agent/preferences',json={'waitlist':True})
        self.assertIn("Waiting-list entry",self.talk("Join the Cardiology waiting list tomorrow")["reply"])
        self.assertEqual(len(self.talk("View my waitlist")["table"]["rows"]),1)

    def test_legacy_connection(self):
        # A pre-migration worker had no per-connection SQLite validator.
        from database import db_setup
        from contextlib import closing
        with closing(sqlite3.connect(db_setup.DB_PATH)) as legacy:
            with self.assertRaisesRegex(sqlite3.OperationalError,"no such function: hsas_valid"):
                legacy.execute("UPDATE appointments SET appointment_time='12:00'")
        self.confirm()
        self.assertIn("booked successfully",self.talk("yes")["reply"])


if __name__=="__main__":
    unittest.main(verbosity=2)

