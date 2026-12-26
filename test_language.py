"""Patient scheduling language tests on an isolated schema and fictional identities."""
import json
import unittest
from unittest.mock import patch
from datetime import datetime
import test_chat_repair as fixtures
from services import patient_language as nl


class Language(unittest.TestCase):
    setUpClass=classmethod(fixtures.Chat.setUpClass.__func__)
    add=fixtures.Chat.add
    scalar=fixtures.Chat.scalar
    login=fixtures.Chat.login
    talk=fixtures.Chat.talk
    confirm=fixtures.Chat.confirm

    def setUp(self):
        fixtures.Chat.setUp(self)
        for i,name in enumerate(["General Medicine","ENT","Dermatology","Neurology","Orthopedics",
                                 "Gastroenterology","Dentistry"],7):
            self.add("departments",i,name=name,department_code="D"+str(i))
            self.add("users",i,username="user"+str(i),role="Doctor",password="test-only-password")
            self.add("doctors",i,full_name="Dr. Example "+str(i),user_id=i,department_id=i,
                     department=name,specialization=name,shift_start="09:00",shift_end="17:00",
                     availability_status="Available")
        self.db.commit()

    def parse(self,msg):
        return nl.extract(self.db,msg,datetime(2026,12,24,21))

    def state(self):
        return json.loads(self.scalar("SELECT context FROM appointment_dialogs"))["routing"]

    def test_variants(self):
        for department,terms in {
            "ENT":["throught pain","throt pain","throght pain","throat pain","THROAT PAIN","ent","ENT","E.N.T.","ear pian","sore throat"],
            "General Medicine":["feaver","fevr","hedache","head ache","fever"],
            "Gastroenterology":["stomac pain","stomuch pain"],
            "Cardiology":["cardiolgy","I want to consult a cardiologist"],
            "Orthopedics":["ortho","back pian","I have been experiencing back pain"],
            "Dentistry":["tooth pian"],"Neurology":["neurologi"],
            "Dermatology":["dermatolgy","Find a doctor for my skin problem"]
        }.items():
            for word in terms:
                with self.subTest(word=word):
                    self.assertIn(department,self.talk(word)["reply"])
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),0)

    def test_intents(self):
        for intent,msg in [
            ("BOOK_APPOINTMENT","book an appointment for fever"),("VIEW_APPOINTMENTS","show my appointments"),
            ("FIND_DOCTOR","Find a doctor for throat pain"),("CHECK_AVAILABILITY","Which doctors are available tomorrow?"),
            ("CANCEL_APPOINTMENT","Cancel my appointment"),("RESCHEDULE_APPOINTMENT","Reschedule my appointment"),
            ("VIEW_REPORTS","Show my blood test report"),("VIEW_PRESCRIPTIONS","Show my prescription"),
            ("SELECT_DEPARTMENT","ENT"),("PROVIDE_SYMPTOM","fever"),("PROVIDE_TIME","10 am"),
            ("SEARCH_DOCTORS","search doctors"),("VIEW_NOTIFICATIONS","show my notifications"),
            ("VIEW_MEDICAL_HISTORY","medical history"),("SELECT_DOCTOR","Dr. Sneha Sharma"),
            ("FIND_DOCTOR","I need a doctor for fever"),("GREETING","hello"),("GENERAL_QUERY","unclear thing"),
            ("BOOK_APPOINTMENT","Appointment for headache"),("BOOK_APPOINTMENT","Can you arrange a consultation?"),
            ("FIND_DOCTOR","I have a fever and want to see a doctor"),("FIND_DOCTOR","Can I meet a doctor tomorrow?"),
            ("CHECK_AVAILABILITY","I need to see an available doctor")]:
            self.assertEqual(self.parse(msg)["intent"],intent,msg)
        self.assertEqual(self.parse("tomorrow morning")["provided"],["PROVIDE_DATE","PROVIDE_TIME"])
        self.assertNotIn("department",self.parse("appointment"))
        self.assertIn("symptom",self.talk("Unrecognizable input")["reply"])

    def test_switch(self):
        self.confirm()
        self.assertIn("Your appointments",self.talk("Show my appointments")["reply"])
        self.assertIn("General Medicine",self.talk("book an appointment for fever")["reply"])
        self.assertEqual(self.state()["intent"],"BOOK_APPOINTMENT")
        self.assertIn("no active",self.talk("yes")["reply"])
        self.assertIn("ENT",self.talk("book appointment for throat pain")["reply"])
        self.assertIn("ENT",self.talk("book me an ENT appointment tomorrow")["reply"])
        self.assertEqual(self.state()["day"],"2026-12-25")
        self.talk("book a cardiology appointment tomorrow morning")
        self.assertEqual(self.state()["period"],"morning")
        self.assertEqual(self.state()["department"],1)
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),0)

    def test_memory(self):
        self.talk("Book an appointment")
        self.talk("throught pain")
        self.assertIn("ENT",self.talk("tomorrow morning")["reply"])
        state=self.state()
        self.assertEqual((state["symptoms"],state["department"],state["day"],state["period"]),
                         (["throat pain"],8,"2026-12-25","morning"))
        self.assertIn("booked successfully",self.talk("any available doctor")["reply"])
        self.assertEqual(self.scalar("SELECT doctor_id FROM appointments"),8)
        self.assertEqual(self.scalar("SELECT count(*) FROM notifications"),2)
        self.assertTrue(self.scalar("SELECT count(*) FROM appointment_decisions"))
        self.assertEqual(self.scalar("PRAGMA integrity_check"),"ok")
        self.assertTrue(any(x["message"]=="throught pain" for x in self.client.get("/api/patient/chat-history").json["history"]))

    def test_execute(self):
        m="Please book an appointment for feaver tomorrow morning with any available doctor"
        a=self.talk(m,"one")
        self.assertIn("booked successfully",a["reply"])
        self.assertEqual(self.talk(m,"one")["visit"],a["visit"])
        self.assertIn("already",self.talk(m)["reply"])
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),1)
        self.assertIn("25/12/2026",a["reply"])
        self.assertIn("AM",a["reply"])
        self.assertTrue(self.talk("cancel my appointment")["table"]["rows"])
        self.assertTrue(self.talk("reschedule my appointment")["table"]["rows"])

    def test_unavailable(self):
        self.db.execute("UPDATE doctors SET availability_status='Unavailable' WHERE id=8")
        self.db.commit()
        self.assertIn("No available slots",self.talk("book an ENT appointment tomorrow")["reply"])
        self.assertIn("No available slots",self.talk("find a doctor for fever tomorrow evening")["reply"])
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),0)

    def test_guard(self):
        self.client.put("/api/appointments/agent/preferences",json={"select_doctor":True})
        for msg in ["fever","tomorrow morning","Find a doctor for throat pain","I need a doctor for fever",
                    "which doctors are available tomorrow?", "do not book ENT","book ENT after 2 pm tomorrow",
                    "book ENT tomorrow unless it rains","fever and ear pain","yes"]:
            self.talk(msg)
            self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),0,msg)
        self.assertIn("Did you mean",self.talk("Book Dr. Sneha Sharm tomorrow")["reply"])

    def test_emergency(self):
        self.confirm()
        for msg in ["severe chest pain","severe breathing difficulty","sudden weakness","loss of consciousness",
                    "book an appointment for sudden vision loss"]:
            self.assertIn("emergency services",self.talk(msg)["reply"])
        self.assertEqual(self.scalar("SELECT count(*) FROM emergency_events"),5)
        self.assertIn("no active",self.talk("yes")["reply"])
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),0)

    def test_shared_patient_routes(self):
        r=self.client.post("/api/chatbot",json={"query":"book an appointment","agent_type":"appointment"})
        self.assertIn("department",r.json["reply"])
        self.assertIn("ENT",self.client.post("/api/chat",json={"message":"throught pain"}).json["reply"])
        r=self.client.post("/api/role-chatbot",json={"message":"tomorrow morning"})
        self.assertIn("ENT",r.json["reply"])
        self.assertIn("booked successfully",self.talk("any available doctor")["reply"])
        self.assertEqual(self.scalar("SELECT doctor_id FROM appointments"),8)
        self.assertEqual(self.client.post("/api/chatbot",json={"query":"inventory","agent_type":"inventory"}).status_code,403)

    def test_delegation_and_reset(self):
        self.assertIn("department",self.talk("Book an appointment with any available doctor")["reply"])
        self.assertIn("booked successfully",self.talk("ENT")["reply"])
        self.talk("Schedule an appointment tomorrow morning")
        self.assertIn("General Medicine",self.talk("feaver")["reply"])
        self.assertEqual(self.state()["period"],"morning")
        self.assertIn("Stopped",self.talk("no")["reply"])
        self.assertIn("no active",self.talk("yes")["reply"])
        self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),1)

    def test_model(self):
        with patch("utils.gemini_chatbot._client") as model:
            gen=model.models.generate_content
            gen.return_value.text=json.dumps(dict(intent="PROVIDE_SYMPTOM",symptom="fever",department="General Medicine"))
            self.assertIn("Did you mean fever",self.talk("I am feeling hot privateidentifier")["reply"])
            self.assertNotIn("privateidentifier",gen.call_args.kwargs["contents"])
            gen.return_value.text='{"sql":"INSERT"}'
            with self.assertLogs("services.patient_language",level="WARNING"):
                self.assertIn("Which symptom",self.talk("I feel hot")["reply"])
                gen.side_effect=TimeoutError()
                self.assertIn("Which symptom",self.talk("I feel hot")["reply"])
            self.assertEqual(self.scalar("SELECT count(*) FROM appointments"),0)
            self.assertIn("booked successfully",self.talk("book ENT tomorrow with any doctor")["reply"])
            self.assertEqual(gen.call_count,3)


if __name__=="__main__":
    unittest.main()

