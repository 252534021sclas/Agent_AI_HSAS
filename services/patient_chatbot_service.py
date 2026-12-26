from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from uuid import uuid4

from database.db_setup import get_db_connection

logger = logging.getLogger(__name__)

PATIENT_ASSISTANT_AGENT_PROMPT = (
    "You are a Patient Assistant Agent for the Hospital Resource Automation System. "
    "Help patients book appointments, find doctors, view appointments, cancel/reschedule appointments, "
    "view prescriptions, medical history, lab reports, and notifications. Ask only missing details. "
    "Use logged-in patient data only. Show results in table format when there are 2 or more columns. "
    "Do not repeat the same table twice. Do not show raw JSON or raw URLs. "
    "Use DD/MM/YYYY date format and 12-hour time format. When booking appointments, guide the patient step by step: "
    "department/symptoms → doctor selection → available slot → confirmation → database update. "
    "Clear old state when a task is completed, cancelled, or a new intent starts."
)


DEPARTMENT_ALIASES = {
    "ent": "ENT",
    "ear nose throat": "ENT",
    "otolaryngology": "ENT",
    "neurology": "Neurology",
    "neuro": "Neurology",
    "cardiology": "Cardiology",
    "cardio": "Cardiology",
    "dermatology": "Dermatology",
    "skin": "Dermatology",
    "ortho": "Orthopedics",
    "orthopedics": "Orthopedics",
    "general medicine": "General Medicine",
}

SPECIALIZATION_FALLBACK = {
    "ent": "ENT Specialist",
    "dermatology": "Dermatologist",
    "cardiology": "Cardiologist",
    "neurology": "Neurologist",
    "pediatrics": "Pediatrician",
    "orthopedics": "Orthopedic Specialist",
    "general medicine": "General Physician",
    "gynecology": "Gynecologist",
}

def _now() -> str:
    return datetime.now().isoformat(sep=" ", timespec="seconds")


def _fmt_date(v: str) -> str:
    try:
        return datetime.strptime(str(v), "%Y-%m-%d").strftime("%d/%m/%Y")
    except Exception:
        return str(v or "")


def _fmt_time(v: str) -> str:
    raw = str(v or "").strip()
    for fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p"):
        try:
            return datetime.strptime(raw, fmt).strftime("%I:%M %p")
        except Exception:
            pass
    return raw


def _table(columns: List[str], rows: List[List[Any]]) -> Dict[str, Any]:
    return {"columns": columns, "rows": [[str(c if c is not None else "") for c in r] for r in rows]}


def _response(success: bool, message: str, table: Optional[Dict[str, Any]] = None, state: Optional[Dict[str, Any]] = None, **extra) -> Dict[str, Any]:
    response_id = extra.get("response_id") or str(uuid4())
    out = {
        "success": success,
        "sender": "bot",
        "message": message,
        "reply": message,
        "response": message,
        "reply_type": "table" if table and table.get("columns") else "text",
        "table": table or {"columns": [], "rows": []},
        "state": state or {},
        "requires_input": bool(extra.get("requires_input", False)),
        "missing_fields": extra.get("missing_fields", []),
        "updated_dashboard": bool(extra.get("updated_dashboard", False)),
        "response_id": response_id,
        "ui": {"type": "table" if table and table.get("columns") else "text"},
        "type": "table" if table and table.get("columns") else "text",
        "columns": (table or {}).get("columns", []),
        "rows": (table or {}).get("rows", []),
    }
    if table and table.get("columns"):
        out["ui"]["table"] = {"columns": table["columns"], "headers": table["columns"], "rows_raw": table["rows"]}
    print("patient_chatbot_response_sent_once:", response_id)
    logger.info("Response Sent: %s", response_id)
    return out


def _extract_date(text: str) -> Optional[str]:
    low = (text or "").lower()
    m_iso = re.search(r"\b(20\d{2})-(\d{2})-(\d{2})\b", low)
    if m_iso:
        return f"{m_iso.group(1)}-{m_iso.group(2)}-{m_iso.group(3)}"
    m_dmy = re.search(r"\b([0-3]?\d)/([01]?\d)/(20\d{2})\b", low)
    if m_dmy:
        try:
            return datetime(int(m_dmy.group(3)), int(m_dmy.group(2)), int(m_dmy.group(1))).date().isoformat()
        except Exception:
            return None
    if "tomorrow" in low:
        return (datetime.now().date() + timedelta(days=1)).isoformat()
    if "today" in low:
        return datetime.now().date().isoformat()
    return None


def _extract_time(text: str) -> Optional[str]:
    low = (text or "").lower()
    m24 = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", low)
    if m24:
        return f"{int(m24.group(1)):02d}:{m24.group(2)}"
    m12 = re.search(r"\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(am|pm)\b", low)
    if not m12:
        return None
    hh = int(m12.group(1))
    mm = int(m12.group(2) or 0)
    mer = m12.group(3)
    if mer == "pm" and hh != 12:
        hh += 12
    if mer == "am" and hh == 12:
        hh = 0
    return f"{hh:02d}:{mm:02d}"


def _extract_appt_id(text: str) -> Optional[int]:
    m = re.search(r"(?:appointment(?:\s*id)?|appt|booking)\s*[:#]?\s*(\d+)", text or "", re.I)
    if m:
        return int(m.group(1))
    return None


def _is_future(date_iso: str, time_hm: str) -> bool:
    try:
        return datetime.strptime(f"{date_iso} {time_hm}", "%Y-%m-%d %H:%M") > datetime.now()
    except Exception:
        return False


def _load_state(conn, user_id: int) -> Dict[str, Any]:
    row = conn.execute("SELECT context_json FROM chatbot_logs WHERE role='patient' AND user_id=? ORDER BY id DESC LIMIT 1", (user_id,)).fetchone()
    if not row:
        return {}
    try:
        return json.loads(row["context_json"] or "{}")
    except Exception:
        return {}


def _save_state(conn, user_id: int, state: Dict[str, Any]) -> None:
    conn.execute(
        "INSERT INTO chatbot_logs(role,user_id,context_json,created_at,updated_at) VALUES(?,?,?,?,?)",
        ("patient", user_id, json.dumps(state), _now(), _now()),
    )


def _patient(conn, user_id: int):
    return conn.execute("SELECT * FROM patients WHERE user_id = ?", (user_id,)).fetchone()


def _normalize_department(conn, text: str) -> Optional[str]:
    low = (text or "").strip().lower()
    if not low:
        return None
    for key, dep in DEPARTMENT_ALIASES.items():
        if len(key) <= 4:
            if re.search(rf"\b{re.escape(key)}\b", low):
                return dep
        elif key in low:
            return dep
    rows = conn.execute("SELECT name, department_code FROM departments").fetchall()
    for r in rows:
        name = str(r["name"] or "")
        code = str(r["department_code"] or "")
        if low == name.lower() or low == code.lower() or low in name.lower():
            return name
    return None


def _readable_spec(dep: str, spec: str) -> str:
    dep_t = str(dep or "").strip()
    spec_t = str(spec or "").strip()
    if spec_t and spec_t.lower() != dep_t.lower():
        return spec_t
    return SPECIALIZATION_FALLBACK.get(dep_t.lower(), f"{dep_t} Specialist" if dep_t else "Specialist")


def _detect_intent(conn, text: str) -> str:
    low = (text or "").strip().lower()
    if not low:
        return "EMPTY"
    if any(k in low for k in ["show my appointments", "view appointments", "my bookings"]):
        return "VIEW_APPOINTMENTS"
    if "cancel" in low and "appointment" in low:
        return "CANCEL_APPOINTMENT"
    if "reschedule" in low:
        return "RESCHEDULE_APPOINTMENT"
    if any(k in low for k in ["find doctor", "show doctors", "doctor list", "available doctors"]):
        return "FIND_DOCTOR"
    if any(k in low for k in ["book appointment", "schedule appointment"]):
        return "BOOK_APPOINTMENT"
    if "report" in low:
        return "VIEW_REPORTS"
    if "prescription" in low or "medicine" in low:
        return "VIEW_PRESCRIPTIONS"
    if "medical history" in low or "history" in low:
        return "VIEW_MEDICAL_HISTORY"
    if _normalize_department(conn, low):
        return "SELECT_DEPARTMENT"
    return "HELP"


def _doctor_rows_by_department(conn, department_name: str) -> List[Dict[str, Any]]:
    sql = """
    SELECT d.id, d.full_name, d.department, d.specialization, d.availability_status
    FROM doctors d
    WHERE lower(trim(d.department)) = lower(trim(?))
      AND lower(coalesce(d.availability_status,'active')) IN ('active','available')
    ORDER BY d.full_name
    """
    logger.info("patient_chat doctor_query=%s params=%s", "doctors_by_department", [department_name])
    rows = conn.execute(sql, (department_name,)).fetchall()
    return [dict(r) for r in rows]


def _available_slots_for_doctor(conn, doctor_id: int, max_rows: int = 5) -> List[Dict[str, str]]:
    sql = """
    SELECT slot_date, slot_time
    FROM doctor_slots
    WHERE doctor_id = ?
      AND lower(coalesce(slot_status,'available')) = 'available'
    ORDER BY slot_date, slot_time
    """
    raw = conn.execute(sql, (doctor_id,)).fetchall()
    out = []
    for r in raw:
        d, t = str(r["slot_date"]), str(r["slot_time"])
        if _is_future(d, t):
            out.append({"date": d, "time": t})
            if len(out) >= max_rows:
                break
    return out


def _build_doctor_selection_payload(conn, department_name: str, message: str, state: Dict[str, Any]) -> Dict[str, Any]:
    doctors = _doctor_rows_by_department(conn, department_name)
    slot_count = 0
    if not doctors:
        logger.info("patient_chat doctors_found=0 selected_department=%s", department_name)
        next_state = {"intent": "FIND_DOCTOR", "selected_department": department_name, "awaiting": "department_selection"}
        return _response(True, "No doctors are currently available for this department. Please try another date or department.", state=next_state)

    options = []
    rows = []
    for i, d in enumerate(doctors, 1):
        slots = _available_slots_for_doctor(conn, int(d["id"]))
        slot_count += len(slots)
        slot_txt = ", ".join(_fmt_time(s["time"]) for s in slots[:4]) if slots else "Slots not available"
        options.append({
            "doctor_id": int(d["id"]),
            "doctor_name": d["full_name"],
            "department": d.get("department") or department_name,
            "specialization": _readable_spec(d.get("department") or department_name, d.get("specialization")),
            "slots": slots,
        })
        rows.append([
            i,
            int(d["id"]),
            d["full_name"],
            d.get("department") or department_name,
            _readable_spec(d.get("department") or department_name, d.get("specialization")),
            slot_txt,
        ])

    next_state = {
        "intent": "FIND_DOCTOR",
        "selected_department": department_name,
        "awaiting": "doctor_selection",
        "doctor_options": options,
        "last_user_request": message,
    }
    logger.info("patient_chat selected_department=%s doctors_found=%s slots_found=%s state=%s", department_name, len(doctors), slot_count, next_state)
    note = "Please choose a doctor by doctor_id, doctor name, or row number."
    if slot_count == 0:
        note += f" Doctors are available in {department_name}, but no future slots are configured. Please ask admin to update doctor availability."
    return _response(
        True,
        note,
        table=_table(["row", "doctor_id", "doctor_name", "department", "specialization", "available_slot"], rows),
        state=next_state,
        requires_input=True,
        missing_fields=["doctor_selection"],
    )


def process_patient_chatbot_message(user_id: int, message: str) -> Dict[str, Any]:
    conn = get_db_connection()
    try:
        text = (message or "").strip()
        if not text:
            return _response(False, "Please enter a message.")
        patient = _patient(conn, user_id)
        if not patient:
            return _response(False, "Patient profile not found.")

        state = _load_state(conn, user_id)
        intent = _detect_intent(conn, text)
        logger.info("patient_chat detected_intent=%s user_id=%s current_state=%s", intent, user_id, state)

        # Department selection from prior find-doctor flow or direct message
        if intent == "SELECT_DEPARTMENT" or (state.get("awaiting") == "department_selection" and intent == "HELP"):
            dep = _normalize_department(conn, text)
            if dep:
                out = _build_doctor_selection_payload(conn, dep, text, state)
                _save_state(conn, user_id, out.get("state", {}))
                conn.commit()
                return out

        # Find doctor
        if intent == "FIND_DOCTOR":
            dep = _normalize_department(conn, text)
            if dep:
                out = _build_doctor_selection_payload(conn, dep, text, state)
                _save_state(conn, user_id, out.get("state", {}))
                conn.commit()
                return out
            deps = conn.execute("SELECT name FROM departments ORDER BY name").fetchall()
            dep_rows = [[i + 1, d["name"]] for i, d in enumerate(deps)]
            next_state = {"intent": "FIND_DOCTOR", "selected_department": None, "awaiting": "department_selection"}
            _save_state(conn, user_id, next_state)
            conn.commit()
            return _response(
                True,
                "Please choose a department.",
                table=_table(["S.No", "Department Name"], dep_rows),
                state=next_state,
                requires_input=True,
                missing_fields=["department_selection"],
            )

        # Book appointment
        if intent == "BOOK_APPOINTMENT":
            dep = _normalize_department(conn, text) or state.get("selected_department")
            if not dep:
                next_state = {"intent": "BOOK_APPOINTMENT", "selected_department": None, "awaiting": "department_selection"}
                _save_state(conn, user_id, next_state)
                conn.commit()
                return _response(True, "Which department do you want to book an appointment for?", state=next_state, requires_input=True, missing_fields=["department"])
            out = _build_doctor_selection_payload(conn, dep, text, state)
            out["state"]["intent"] = "BOOK_APPOINTMENT"
            _save_state(conn, user_id, out.get("state", {}))
            conn.commit()
            return out

        # Doctor selection by serial/name/name+time
        if state.get("awaiting") == "doctor_selection":
            options = state.get("doctor_options") or []
            chosen = None
            low = text.lower()
            if re.fullmatch(r"\s*\d+\s*", text):
                idx = int(text.strip()) - 1
                if 0 <= idx < len(options):
                    chosen = options[idx]
            if not chosen:
                for opt in options:
                    if str(opt.get("doctor_name", "")).lower() in low or low in str(opt.get("doctor_name", "")).lower():
                        chosen = opt
                        break
            if not chosen:
                return _response(True, "Please select doctor by S.No or doctor name.", state=state, requires_input=True, missing_fields=["doctor_selection"])
            req_time = _extract_time(text)
            slots = chosen.get("slots") or []
            if req_time:
                slot = next((s for s in slots if s["time"] == req_time), None)
                if not slot:
                    return _response(False, "Slots not available. Please select another doctor or date.")
                chosen_slot = slot
            else:
                if not slots:
                    return _response(False, "Slots not available. Please select another doctor or date.")
                chosen_slot = slots[0]

            # booking transaction
            dup = conn.execute(
                "SELECT id FROM appointments WHERE patient_id=? AND appointment_date=? AND appointment_time=? AND lower(status) IN ('booked','rescheduled','approved','pending') LIMIT 1",
                (patient["id"], chosen_slot["date"], chosen_slot["time"]),
            ).fetchone()
            if dup:
                return _response(False, f"You already have an active appointment at {_fmt_time(chosen_slot['time'])} on {_fmt_date(chosen_slot['date'])}.")
            taken = conn.execute(
                "SELECT id FROM appointments WHERE doctor_id=? AND appointment_date=? AND appointment_time=? AND lower(status) IN ('booked','rescheduled','approved','pending') LIMIT 1",
                (int(chosen["doctor_id"]), chosen_slot["date"], chosen_slot["time"]),
            ).fetchone()
            if taken:
                return _response(False, "That slot was just booked. Please select another slot.")
            dep_row = conn.execute("SELECT id FROM departments WHERE lower(name)=lower(?) LIMIT 1", (chosen["department"],)).fetchone()
            token = conn.execute("SELECT COALESCE(MAX(token_number),0)+1 FROM appointments WHERE doctor_id=? AND appointment_date=?", (int(chosen["doctor_id"]), chosen_slot["date"])).fetchone()[0]
            code = f"APT-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:6].upper()}"
            conn.execute(
                """
                INSERT INTO appointments(appointment_id,patient_id,patient_name,doctor_id,doctor_name,department_id,department,appointment_date,appointment_time,token_number,status,visit_type,reason_for_visit,notes,booking_source,ai_insight,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    code, patient["id"], patient["full_name"], int(chosen["doctor_id"]), chosen["doctor_name"],
                    int(dep_row["id"]) if dep_row else None, chosen["department"], chosen_slot["date"], chosen_slot["time"], token,
                    "Booked", "Consultation", state.get("last_user_request") or "Booked from chatbot", None, "chatbot", "Booked via patient chatbot", _now(),
                ),
            )
            appt_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "UPDATE doctor_slots SET slot_status='Booked', updated_at=? WHERE doctor_id=? AND slot_date=? AND slot_time=?",
                (_now(), int(chosen["doctor_id"]), chosen_slot["date"], chosen_slot["time"]),
            )
            done_state = {"intent": "BOOK_APPOINTMENT", "selected_department": chosen["department"], "awaiting": None}
            _save_state(conn, user_id, done_state)
            conn.commit()
            return _response(
                True,
                "Your appointment is booked successfully.",
                table=_table(["Appointment ID", "Doctor", "Department", "Date", "Time", "Status"], [[appt_id, chosen["doctor_name"], chosen["department"], _fmt_date(chosen_slot["date"]), _fmt_time(chosen_slot["time"]), "Booked"]]),
                state=done_state,
                updated_dashboard=True,
            )

        if intent == "VIEW_APPOINTMENTS":
            rows = conn.execute("SELECT id, doctor_name, department, appointment_date, appointment_time, status FROM appointments WHERE patient_id=? ORDER BY appointment_date DESC, appointment_time DESC LIMIT 50", (patient["id"],)).fetchall()
            if not rows:
                return _response(True, "You have no appointments yet.")
            return _response(True, "Here are your appointments.", table=_table(["Appointment ID", "Doctor", "Department", "Date", "Time", "Status"], [[r["id"], r["doctor_name"], r["department"], _fmt_date(r["appointment_date"]), _fmt_time(r["appointment_time"]), r["status"]] for r in rows]))

        if intent == "CANCEL_APPOINTMENT":
            appt_id = _extract_appt_id(text)
            if not appt_id:
                return _response(True, "Please provide appointment ID to cancel.", requires_input=True, missing_fields=["appointment_id"])
            ap = conn.execute("SELECT * FROM appointments WHERE id=? AND patient_id=?", (appt_id, patient["id"])).fetchone()
            if not ap:
                return _response(False, "Invalid appointment ID.")
            conn.execute("UPDATE appointments SET status='Cancelled', ai_insight=? WHERE id=?", ("Cancelled via patient chatbot", appt_id))
            conn.execute("UPDATE doctor_slots SET slot_status='Available', updated_at=? WHERE doctor_id=? AND slot_date=? AND slot_time=?", (_now(), ap["doctor_id"], ap["appointment_date"], ap["appointment_time"]))
            conn.commit()
            return _response(True, "Appointment cancelled successfully.", updated_dashboard=True)

        if intent == "RESCHEDULE_APPOINTMENT":
            appt_id = _extract_appt_id(text)
            date_iso = _extract_date(text)
            time_hm = _extract_time(text)
            if not appt_id:
                return _response(True, "Please provide appointment ID.", requires_input=True, missing_fields=["appointment_id"])
            if not date_iso or not time_hm:
                return _response(True, "Please provide new date and time. Example: 03/05/2026 at 11:30 AM.", requires_input=True, missing_fields=["date", "time"])
            ap = conn.execute("SELECT * FROM appointments WHERE id=? AND patient_id=?", (appt_id, patient["id"])).fetchone()
            if not ap:
                return _response(False, "Invalid appointment ID.")
            ok = conn.execute("SELECT 1 FROM doctor_slots WHERE doctor_id=? AND slot_date=? AND slot_time=? AND lower(slot_status)='available' LIMIT 1", (ap["doctor_id"], date_iso, time_hm)).fetchone()
            if not ok:
                return _response(False, "Requested slot unavailable.")
            conn.execute("UPDATE doctor_slots SET slot_status='Available', updated_at=? WHERE doctor_id=? AND slot_date=? AND slot_time=?", (_now(), ap["doctor_id"], ap["appointment_date"], ap["appointment_time"]))
            conn.execute("UPDATE appointments SET appointment_date=?, appointment_time=?, status='Rescheduled', ai_insight=? WHERE id=?", (date_iso, time_hm, "Rescheduled via patient chatbot", appt_id))
            conn.execute("UPDATE doctor_slots SET slot_status='Booked', updated_at=? WHERE doctor_id=? AND slot_date=? AND slot_time=?", (_now(), ap["doctor_id"], date_iso, time_hm))
            conn.commit()
            return _response(True, "Appointment rescheduled successfully.", table=_table(["Appointment ID", "Date", "Time", "Status"], [[appt_id, _fmt_date(date_iso), _fmt_time(time_hm), "Rescheduled"]]), updated_dashboard=True)

        if intent == "VIEW_REPORTS":
            rows = conn.execute("SELECT id, COALESCE(report_title,title,'Report') AS report_name, COALESCE(report_type,department,'General') AS test_name, report_date, status FROM reports WHERE patient_id=? ORDER BY report_date DESC, id DESC LIMIT 30", (patient["id"],)).fetchall()
            if not rows:
                return _response(True, "No reports found.")
            return _response(True, "Here are your reports.", table=_table(["Report Name", "Test Name", "Date", "Status", "Download PDF"], [[r["report_name"], r["test_name"], _fmt_date(r["report_date"]), r["status"], f"/report/download/{r['id']}"] for r in rows]))

        if intent == "VIEW_PRESCRIPTIONS":
            rows = conn.execute("SELECT medicine_name, dosage, COALESCE(timing,schedule,'-') AS timing, duration_days, COALESCE(instructions,'-') AS food_instruction FROM prescriptions WHERE patient_id=? ORDER BY id DESC LIMIT 30", (patient["id"],)).fetchall()
            if not rows:
                return _response(True, "No prescriptions found.")
            return _response(True, "Here are your prescriptions.", table=_table(["Medicine", "Dosage", "Timing", "Duration", "Food Instruction"], [[r["medicine_name"], r["dosage"], r["timing"], f"{r['duration_days']} day(s)", r["food_instruction"]] for r in rows]))

        if intent == "VIEW_MEDICAL_HISTORY":
            rows = conn.execute("SELECT doctor_name, department, appointment_date, appointment_time, status FROM appointments WHERE patient_id=? ORDER BY appointment_date DESC LIMIT 20", (patient["id"],)).fetchall()
            if not rows:
                return _response(True, "No medical history found.")
            return _response(True, "Here is your medical history.", table=_table(["Doctor", "Department", "Date", "Time", "Status"], [[r["doctor_name"], r["department"], _fmt_date(r["appointment_date"]), _fmt_time(r["appointment_time"]), r["status"]] for r in rows]))

        return _response(
            True,
            (
                "Patient Assistant is ready. I can help with finding doctors, booking appointments, "
                "viewing appointments, cancelling/rescheduling, prescriptions, medical history, lab reports, and notifications. "
                "Please tell me what you want to do."
            ),
            state={
                "intent": state.get("intent"),
                "selected_department": state.get("selected_department"),
                "awaiting": state.get("awaiting"),
                "agent_prompt": PATIENT_ASSISTANT_AGENT_PROMPT,
            },
        )
    except Exception:
        logger.exception("patient_chat processing_error")
        return _response(False, "Sorry, I could not process that request right now. Please try again.")
    finally:
        conn.close()
