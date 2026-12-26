CREATE TABLE IF NOT EXISTS platform_changes(id INTEGER PRIMARY KEY, version INTEGER);
CREATE UNIQUE INDEX appointment_ops_v1 ON appointments(doctor_id,appointment_date,appointment_time)
 WHERE lower(status) NOT IN ('cancelled','no-show');
CREATE INDEX ops_calendar ON appointments(appointment_date,status);
CREATE TABLE appointment_preferences(
 patient_id INTEGER PRIMARY KEY REFERENCES patients(id), settings TEXT NOT NULL, updated TEXT NOT NULL);
CREATE TABLE appointment_events(
 id INTEGER PRIMARY KEY, event_key TEXT UNIQUE NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
 source TEXT NOT NULL, target TEXT NOT NULL, correlation TEXT NOT NULL, created TEXT NOT NULL,
 priority INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0, due TEXT DEFAULT '', result TEXT,
 state TEXT DEFAULT 'pending' CHECK(state IN ('pending','done','review','failed','withdrawn')));
CREATE INDEX ops_queue ON appointment_events(state,due,priority);
CREATE TABLE appointment_decisions(
 id INTEGER PRIMARY KEY,event_id INTEGER REFERENCES appointment_events(id),created TEXT NOT NULL,
 patient_id INTEGER,doctor_id INTEGER,visit INTEGER,scenario TEXT,action TEXT,reason TEXT,
 rules TEXT,prior TEXT,outcome TEXT,status TEXT,notified INTEGER,error TEXT);
CREATE INDEX ops_memory ON appointment_decisions(patient_id,created);
CREATE TABLE appointment_waitlist(
 id INTEGER PRIMARY KEY,patient_id INTEGER REFERENCES patients(id),department_id INTEGER REFERENCES departments(id),
 doctor_id INTEGER REFERENCES doctors(id),first_day TEXT,last_day TEXT,created TEXT,
 priority INTEGER DEFAULT 0,clinician INTEGER REFERENCES doctors(id),status TEXT DEFAULT 'waiting'
 CHECK(status IN ('waiting','allocated','withdrawn','expired')),visit INTEGER REFERENCES appointments(id));
CREATE UNIQUE INDEX ops_wait ON appointment_waitlist(patient_id,department_id) WHERE status='waiting';
CREATE TABLE appointment_tracking(
 visit INTEGER PRIMARY KEY REFERENCES appointments(id),attendance TEXT DEFAULT 'unknown',
 started TEXT,estimate TEXT,parent INTEGER REFERENCES appointments(id),event INTEGER UNIQUE REFERENCES appointment_events(id));
CREATE TABLE appointment_predictions(day TEXT,department INTEGER REFERENCES departments(id),evidence TEXT,
 PRIMARY KEY(day,department));
CREATE TABLE appointment_clock(task TEXT PRIMARY KEY,due TEXT,summary TEXT);
CREATE TABLE appointment_links(
 source TEXT,record INTEGER,kind TEXT,visit INTEGER REFERENCES appointments(id),status TEXT,updated TEXT,
 PRIMARY KEY(source,record,kind));
CREATE TRIGGER ops_insert BEFORE INSERT ON appointments
 WHEN lower(new.status) NOT IN ('cancelled','no-show','completed')
 BEGIN
 SELECT CASE WHEN hsas_valid(new.patient_id,new.doctor_id,new.appointment_date,new.appointment_time,0,new.booking_source)=0
 THEN RAISE(ABORT,'Unavailable appointment time or scheduling conflict') END;
 END;
CREATE TRIGGER ops_update BEFORE UPDATE ON appointments
 WHEN (old.appointment_date<>new.appointment_date OR old.appointment_time<>new.appointment_time OR old.doctor_id<>new.doctor_id
 OR old.patient_id<>new.patient_id OR (lower(old.status) IN ('cancelled','no-show','completed') AND lower(new.status) NOT IN ('cancelled','no-show','completed')))
 BEGIN
 SELECT CASE WHEN hsas_valid(new.patient_id,new.doctor_id,new.appointment_date,new.appointment_time,new.id,'change')=0
 THEN RAISE(ABORT,'Unavailable appointment time or scheduling conflict') END;
 END;
CREATE TRIGGER ops_release AFTER UPDATE ON appointments
 WHEN lower(old.status) NOT IN ('cancelled','no-show','completed') AND
 (old.appointment_date<>new.appointment_date OR old.appointment_time<>new.appointment_time OR old.doctor_id<>new.doctor_id
 OR lower(new.status) IN ('cancelled','no-show'))
 BEGIN
 INSERT INTO doctor_slots(doctor_id,slot_date,slot_time,slot_status,created_at,updated_at)
 VALUES(old.doctor_id,old.appointment_date,old.appointment_time,'Available',datetime('now'),datetime('now'))
 ON CONFLICT(doctor_id,slot_date,slot_time) DO UPDATE SET slot_status='Available',updated_at=datetime('now');
 UPDATE appointment_tracking SET estimate=NULL,started=NULL,attendance='unknown' WHERE visit=new.id;
 INSERT INTO appointment_events(event_key,kind,payload,source,target,correlation,created)
 VALUES(lower(hex(randomblob(16))),'SLOT_AVAILABLE',json_object('doctor',old.doctor_id,'day',old.appointment_date,
 'time',old.appointment_time,'visit',old.id,'status',new.status),'Appointment','Appointment',old.appointment_id,datetime('now','+330 minutes'));
 END;
CREATE TRIGGER ops_links AFTER UPDATE OF status ON appointments
 BEGIN
 UPDATE appointment_links SET status=new.status,updated=datetime('now','+330 minutes') WHERE visit=new.id;
 END;
CREATE TRIGGER ops_follow0 AFTER INSERT ON consultations
 WHEN new.follow_up_date IS NOT NULL AND new.follow_up_date<>'' AND lower(new.consultation_status)='completed'
 BEGIN
 INSERT OR IGNORE INTO appointment_events(event_key,kind,payload,source,target,correlation,created)
 VALUES('followup:'||new.id,'followup',json_object('record',new.id,'patient',new.patient_id,'doctor',new.doctor_id),
 'Clinical','Appointment',new.consultation_id,datetime('now','+330 minutes'));
 END;
CREATE TRIGGER ops_follow1 AFTER UPDATE OF follow_up_date,consultation_status ON consultations
 WHEN new.follow_up_date IS NOT NULL AND new.follow_up_date<>'' AND lower(new.consultation_status)='completed'
 BEGIN
 INSERT OR IGNORE INTO appointment_events(event_key,kind,payload,source,target,correlation,created)
 VALUES('followup:'||new.id,'followup',json_object('record',new.id,'patient',new.patient_id,'doctor',new.doctor_id),
 'Clinical','Appointment',new.consultation_id,datetime('now','+330 minutes'));
 END;

