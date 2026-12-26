
from __future__ import annotations

import json
import secrets
from werkzeug.security import generate_password_hash
import logging
import os
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from uuid import uuid4

from database.db_setup import get_db_connection
from services.admin_service import (
    admin_update_appointment,
    create_department,
    get_admin_analytics,
    get_inventory_alerts,
    get_patient_history_snapshot,
    list_appointments_for_admin,
    list_doctors_with_load,
    parse_shift_from_text,
    update_doctor_shift,
)
from services.audit_service import fetch_audit_logs, log_audit_event
from services.lab_service import (
    book_lab_slot,
    cancel_lab_slot,
    create_lab_request,
    create_test_package,
    get_critical_alerts,
    get_result_trends,
    handle_lab_chat_command,
    list_lab_requests,
    reschedule_lab_slot,
    update_lab_request_status,
)
from agents.patient_flow_agent import (
    get_all_beds,
    get_department_queue,
    get_flow_alerts,
    handle_patient_flow_chat_command,
    transition_patient_stage,
)
from agents.diagnostic_agent import get_all_lab_tests, get_critical_results, get_diagnostic_stats

DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")
TIME_12H_RE = re.compile(r"\b(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*([ap]m)\b", re.IGNORECASE)
DATETIME_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})[ T]([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?\b")
TIME_PLAIN_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b(?!\s*[APap][Mm])")
ID_RE = re.compile(r"\b(\d+)\b")
TEST_ID_RE = re.compile(r"\b(TEST\d+)\b", re.IGNORECASE)
DOCTOR_ID_RE = re.compile(r"(?:doctor(?:[\s_]*id)?|dr(?:\.|\s)?id)\s*[:#]?\s*(\d+)", re.IGNORECASE)
APPOINTMENT_ID_RE = re.compile(r"(?:appointment(?:_id)?|appt(?:_id)?|booking(?:_id)?)\s*[:#]?\s*(\d+)", re.IGNORECASE)
logger = logging.getLogger(__name__)
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))


def _now() -> str:
    return datetime.now().isoformat(sep=' ', timespec='seconds')


def _today() -> str:
    return datetime.now().date().isoformat()

def _now_hm() -> str:
    return datetime.now().strftime('%H:%M')


def _normalize_role(role: str) -> str:
    return {
        'patient': 'patient',
        'doctor': 'doctor',
        'administrator': 'admin',
        'admin': 'admin',
        'lab': 'lab',
        'patient_flow': 'patient_flow',
        'patient-flow': 'patient_flow',
        'diagnostic': 'diagnostic',
    }.get((role or '').strip().lower(), 'unknown')


def _response(success: bool, message: str, reply_type: str = 'text', table=None, **kwargs):
    formatted_message = _format_text_datetime_for_ui(message)
    formatted_reply = _format_text_datetime_for_ui(kwargs.get('reply', message))
    payload = {
        'success': success,
        'message': formatted_message,
        'reply_type': reply_type,
        'reply': formatted_reply,
        'table': table or {'columns': [], 'rows': []},
        'next_action': kwargs.get('next_action'),
        'requires_input': kwargs.get('requires_input', False),
        'missing_fields': kwargs.get('missing_fields', []),
        'updated_dashboard': kwargs.get('updated_dashboard', False),
    }
    payload['response'] = payload['reply']
    ui = {'type': payload['reply_type']}
    if payload['table'].get('columns'):
        ui['table'] = {
            'columns': payload['table']['columns'],
            'headers': payload['table']['columns'],
            'rows_raw': payload['table']['rows'],
        }
    if kwargs.get('quick_replies'):
        ui['quick_replies'] = kwargs['quick_replies']
    payload['ui'] = ui
    return payload


def _table(columns: List[str], rows: List[List[Any]]) -> Dict[str, Any]:
    normalized_columns = [str(c) for c in (columns or [])]
    normalized_rows: List[List[str]] = []
    for row in rows or []:
        out_row: List[str] = []
        for i, cell in enumerate(row):
            col = normalized_columns[i] if i < len(normalized_columns) else ''
            out_row.append(_format_cell_value_for_ui(col, cell))
        normalized_rows.append(out_row)
    return {'columns': normalized_columns, 'rows': normalized_rows}


def format_time_12hr(time_str: str) -> str:
    raw = str(time_str or '').strip()
    if not raw:
        return raw
    for fmt in ('%H:%M', '%H:%M:%S', '%I:%M %p', '%I:%M:%S %p'):
        try:
            return datetime.strptime(raw, fmt).strftime('%I:%M %p')
        except ValueError:
            continue
    parsed = _extract_time(raw)
    if parsed:
        return datetime.strptime(parsed, '%H:%M').strftime('%I:%M %p')
    return raw


def format_date_readable(date_str: str) -> str:
    raw = str(date_str or '').strip()
    if not raw:
        return raw
    for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(raw, fmt).strftime('%d/%m/%Y')
        except ValueError:
            continue
    return raw


def _format_datetime_readable(value: str) -> str:
    raw = str(value or '').strip()
    if not raw:
        return raw
    if DATE_RE.fullmatch(raw):
        return raw
    try:
        dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))
        return dt.strftime('%d/%m/%Y, %I:%M %p')
    except Exception:
        pass
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M'):
        try:
            dt = datetime.strptime(raw, fmt)
            return dt.strftime('%d/%m/%Y, %I:%M %p')
        except ValueError:
            continue
    return raw


def _format_cell_value_for_ui(column_name: str, value: Any) -> str:
    raw = str(value) if value is not None else ''
    txt = raw.strip()
    if not txt:
        return ''
    col = str(column_name or '').strip().lower()
    # Do not mutate URL/path-like values.
    if 'download' in col or txt.startswith('/static/') or '://' in txt or '\\' in txt:
        return raw

    if _format_datetime_readable(txt) != txt:
        return _format_datetime_readable(txt)
    if DATETIME_RE.fullmatch(txt):
        return _format_datetime_readable(txt)
    if DATE_RE.fullmatch(txt):
        return format_date_readable(txt)
    if TIME_RE.fullmatch(txt):
        return format_time_12hr(txt)

    if any(k in col for k in ['date', 'created_at', 'updated_at', 'requested', 'visit', 'report']):
        if DATETIME_RE.search(txt):
            return _format_text_datetime_for_ui(txt)
        if DATE_RE.search(txt):
            return _format_text_datetime_for_ui(txt)
    if 'time' in col:
        if TIME_RE.search(txt):
            return _format_text_datetime_for_ui(txt)
    return raw


def _format_text_datetime_for_ui(text: Any) -> str:
    raw = str(text or '')
    if not raw:
        return raw
    exact_dt = _format_datetime_readable(raw)
    if exact_dt != raw:
        return exact_dt

    def repl_dt(match):
        date_part = match.group(1)
        hh = int(match.group(2))
        mm = int(match.group(3))
        composed = f'{date_part} {hh:02d}:{mm:02d}'
        return _format_datetime_readable(composed)

    out = DATETIME_RE.sub(repl_dt, raw)
    out = DATE_RE.sub(lambda m: format_date_readable(m.group(1)), out)
    out = TIME_PLAIN_RE.sub(lambda m: format_time_12hr(f"{int(m.group(1)):02d}:{m.group(2)}"), out)
    return out


def _extract_date(text: str) -> Optional[str]:
    text = text or ''
    m = DATE_RE.search(text)
    if m:
        return m.group(1)
    m2 = re.search(r'\b([0-3]?\d)/([01]?\d)/(20\d{2})\b', text)
    if m2:
        try:
            return datetime(int(m2.group(3)), int(m2.group(2)), int(m2.group(1))).date().isoformat()
        except ValueError:
            pass
    t = text.lower()
    if 'today' in t:
        return _today()
    if 'tomorrow' in t:
        return (datetime.now().date() + timedelta(days=1)).isoformat()
    return None


def _extract_time(text: str) -> Optional[str]:
    raw = text or ''
    m = TIME_RE.search(raw)
    if m:
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    m12 = TIME_12H_RE.search(raw)
    if not m12:
        return None
    hour = int(m12.group(1))
    minute = int(m12.group(2) or 0)
    ampm = m12.group(3).lower()
    if ampm == 'pm' and hour != 12:
        hour += 12
    if ampm == 'am' and hour == 12:
        hour = 0
    return f"{hour:02d}:{minute:02d}"


def _extract_counter_name(text: str) -> Optional[str]:
    raw = str(text or '').strip()
    if not raw:
        return None
    in_match = re.search(r'\bin\s+([a-z0-9][a-z0-9\-\s]*)$', raw, re.IGNORECASE)
    if in_match:
        value = re.sub(r'\s+', ' ', in_match.group(1)).strip()
        if any(k in value.lower() for k in ['counter', 'room', 'lab']):
            return value
    m = re.search(r'\b(?:counter|room)\s*[:#\-]?\s*([a-z0-9][a-z0-9\-\s]*)', raw, re.IGNORECASE)
    if m:
        value = re.sub(r'\s+', ' ', m.group(1)).strip()
        if value:
            if value.lower().startswith('counter') or value.lower().startswith('room'):
                return value
            return f'COUNTER-{value}'
    return None


def _extract_patient_id_for_lab(message: str) -> Optional[int]:
    raw = str(message or '')
    m = re.search(r'\bpatient(?:\s*id)?\s*[:#]?\s*(\d+)\b', raw, re.IGNORECASE)
    if m:
        return int(m.group(1))
    return None


def _extract_lab_request_id(message: str) -> Optional[int]:
    raw = str(message or '')
    m = re.search(r'\b(?:lab\s*request|request|test)\s*(?:id)?\s*[:#]?\s*(\d+)\b', raw, re.IGNORECASE)
    if m:
        return int(m.group(1))
    return None


def _extract_lab_appointment_ref_or_id(message: str) -> tuple[Optional[str], Optional[int]]:
    raw = str(message or '')
    ref = re.search(r'\b(LABAPT-[A-Z0-9\-]+)\b', raw, re.IGNORECASE)
    if ref:
        return ref.group(1).upper(), None
    id_match = re.search(r'\b(?:appointment|slot)\s*(?:id)?\s*[:#]?\s*(\d+)\b', raw, re.IGNORECASE)
    if id_match:
        return None, int(id_match.group(1))
    return None, None


def _extract_report_update_fields(message: str) -> Dict[str, Optional[str]]:
    raw = str(message or '').strip()
    out: Dict[str, Optional[str]] = {
        'report_id': None,
        'result': None,
        'status': None,
        'remarks': None,
    }
    if not raw:
        return out

    rid = re.search(r'\breport(?:\s*id)?\s*[:#]?\s*(\d+)\b', raw, re.IGNORECASE)
    if rid:
        out['report_id'] = rid.group(1)
    else:
        only_num = re.fullmatch(r'.*?\b(\d+)\b.*', raw)
        if only_num and re.search(r'\bupdate|modify|edit\b', raw, re.IGNORECASE):
            out['report_id'] = only_num.group(1)

    status_match = re.search(
        r'\bstatus\s*[:=]?\s*(completed|delivered|pending|in\s*progress|ready|report\s*ready|cancelled)\b',
        raw,
        re.IGNORECASE,
    )
    if status_match:
        out['status'] = re.sub(r'\s+', ' ', status_match.group(1)).strip().title()
    elif re.search(r'\bmark\b.*\b(completed|delivered|pending|ready)\b', raw, re.IGNORECASE):
        m = re.search(r'\b(completed|delivered|pending|ready)\b', raw, re.IGNORECASE)
        if m:
            out['status'] = m.group(1).title()

    result_match = re.search(r'\bresult(?:_summary)?\s*[:=]\s*(.+?)(?=\s+\b(?:status|remarks?)\b|$)', raw, re.IGNORECASE)
    if result_match:
        out['result'] = result_match.group(1).strip()
    else:
        result_after_for = re.search(r'\bwith\s+result\s+(.+?)(?=\s+\b(?:status|remarks?)\b|$)', raw, re.IGNORECASE)
        if result_after_for:
            out['result'] = result_after_for.group(1).strip()

    remarks_match = re.search(r'\bremarks?\s*[:=]\s*(.+)$', raw, re.IGNORECASE)
    if remarks_match:
        out['remarks'] = remarks_match.group(1).strip()
    else:
        plain_remarks = re.search(r'\bremarks?\s+(.+)$', raw, re.IGNORECASE)
        if plain_remarks:
            out['remarks'] = plain_remarks.group(1).strip()
    if not out.get('remarks') and re.search(r'\bnote[s]?\s*[:=]\s*(.+)$', raw, re.IGNORECASE):
        m = re.search(r'\bnote[s]?\s*[:=]\s*(.+)$', raw, re.IGNORECASE)
        if m:
            out['remarks'] = m.group(1).strip()

    return out


def _extract_package_name(message: str) -> Optional[str]:
    raw = str(message or '').strip()
    if not raw:
        return None
    known = [
        'full body checkup',
        'diabetes package',
        'heart health package',
        'liver function package',
        'kidney screening package',
        'thyroid package',
    ]
    low = raw.lower()
    for item in known:
        if item in low:
            return item

    patterns = [
        r'\bpackage\s*[:\-]?\s*([a-z0-9][a-z0-9\s\-\&]+)$',
        r'\bcreate\s+package\s+([a-z0-9][a-z0-9\s\-\&]+)$',
        r'\brequest\s+package\s+([a-z0-9][a-z0-9\s\-\&]+)$',
    ]
    for pat in patterns:
        m = re.search(pat, raw, re.IGNORECASE)
        if m:
            value = re.sub(r'\s+', ' ', m.group(1)).strip(' .')
            if value:
                return value
    return None


def _date_to_ddmmyyyy(date_str: str) -> str:
    raw = str(date_str or '').strip()
    if not raw:
        return raw
    for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(raw, fmt).strftime('%d/%m/%Y')
        except ValueError:
            continue
    return raw


def _datetime_to_ddmmyyyy_12h(value: str) -> str:
    raw = str(value or '').strip()
    if not raw:
        return raw
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M'):
        try:
            return datetime.strptime(raw, fmt).strftime('%d/%m/%Y %I:%M %p')
        except ValueError:
            continue
    return raw


def _extract_id(text: str) -> Optional[int]:
    m = ID_RE.search(text or '')
    return int(m.group(1)) if m else None


def _extract_test_id(text: str) -> Optional[str]:
    raw = str(text or '')
    m = TEST_ID_RE.search(raw)
    if m:
        return m.group(1).upper()
    n = re.search(r'\btest(?:\s*id)?\s*[:#]?\s*(\d+)\b', raw, re.IGNORECASE)
    if n:
        return f"TEST{int(n.group(1)):05d}"
    return None


def _extract_test_result_update_fields(message: str) -> Dict[str, Optional[str]]:
    raw = str(message or '').strip()
    out: Dict[str, Optional[str]] = {'test_id': None, 'result': None}
    if not raw:
        return out

    out['test_id'] = _extract_test_id(raw)

    patterns = [
        r'\bresult\s+to\s+([a-z][a-z0-9 _\-]+)\b',
        r'\bset\s+result\s+(?:for\s+)?(?:test\s+)?(?:TEST\d+|\d+)\s+as\s+([a-z][a-z0-9 _\-]+)\b',
        r'\bchange\s+result\s+of\s+(?:test\s+)?(?:TEST\d+|\d+)\s+to\s+([a-z][a-z0-9 _\-]+)\b',
        r'\bas\s+([a-z][a-z0-9 _\-]+)\b',
        r'\bto\s+([a-z][a-z0-9 _\-]+)\b',
    ]
    for pat in patterns:
        m = re.search(pat, raw, re.IGNORECASE)
        if m:
            result = re.sub(r'\s+', ' ', m.group(1)).strip(' .')
            if result:
                out['result'] = result.title()
                break
    return out


def _extract_doctor_id(text: str) -> Optional[int]:
    raw = text or ''
    m = DOCTOR_ID_RE.search(raw)
    if m:
        return int(m.group(1))
    if re.fullmatch(r"\s*\d+\s*", raw):
        return int(raw.strip())
    return None


def _extract_appointment_id(text: str) -> Optional[int]:
    raw = text or ''
    m = APPOINTMENT_ID_RE.search(raw)
    if m:
        return int(m.group(1))
    # Preserve convenience for messages like "cancel 123"
    if re.search(r'\b(cancel|reschedule|appointment|booking)\b', raw, re.IGNORECASE):
        return _extract_id(raw)
    return None


def _extract_doctor_name_for_cancel(text: str) -> Optional[str]:
    raw = str(text or '').strip()
    if not raw:
        return None
    m = re.search(
        r'\bwith\s+(?:dr\.?\s*)?([a-z][a-z\s]{1,60}?)(?:\s+(?:on|at|for|appointment|booking)\b|$)',
        raw,
        re.IGNORECASE,
    )
    if not m:
        return None
    name = re.sub(r'\s+', ' ', m.group(1)).strip()
    return name if len(name) >= 2 else None


def _extract_patient_lookup(message: str) -> Dict[str, Optional[str]]:
    raw = str(message or '').strip()
    out: Dict[str, Optional[str]] = {'patient_id': None, 'patient_name': None}
    if not raw:
        return out
    id_match = re.search(r'\bpatient\s*id\s*[:#]?\s*(\d+)\b', raw, re.IGNORECASE)
    if not id_match:
        id_match = re.search(r'\bdetails\s+of\s+patient\s+(\d+)\b', raw, re.IGNORECASE)
    if id_match:
        out['patient_id'] = id_match.group(1)
        return out
    # fallback numeric-only queries like "patient 101" (only if explicitly patient context)
    generic_id = re.search(r'\bpatient\s+(\d+)\b', raw, re.IGNORECASE)
    if generic_id:
        out['patient_id'] = generic_id.group(1)
        return out
    generic_name = re.search(
        r'^\s*(?:show\s+)?patient\s+(?!id\b|details?\b|history\b|report\b)([a-z][a-z\s]{1,80})\s*$',
        raw,
        re.IGNORECASE,
    )
    if generic_name:
        candidate = re.sub(r'\s+', ' ', generic_name.group(1)).strip()
        if candidate and not candidate.isdigit():
            out['patient_name'] = candidate
            return out

    name_patterns = [
        r'\bsearch\s+patient\s+(.+)$',
        r'\bfind\s+patient\s+(.+)$',
        r'\bshow\s+patient\s+details\s+for\s+(.+)$',
        r'\bshow\s+details\s+of\s+(.+)$',
        r'\bpatient\s+details\s+for\s+(.+)$',
    ]
    candidate = None
    for pat in name_patterns:
        m = re.search(pat, raw, re.IGNORECASE)
        if m:
            candidate = m.group(1).strip()
            break
    if candidate:
        candidate = re.sub(r'^(?:patient\s*)', '', candidate, flags=re.IGNORECASE).strip()
        candidate = re.sub(r'^(?:dr\.?\s*)', '', candidate, flags=re.IGNORECASE).strip()
        if candidate and not candidate.isdigit():
            out['patient_name'] = candidate
    return out


def _extract_doctor_patient_search_input(message: str) -> Dict[str, Optional[str]]:
    raw = str(message or '').strip()
    out: Dict[str, Optional[str]] = {'patient_id': None, 'appointment_id': None, 'patient_name': None}
    if not raw:
        return out
    lower_raw = raw.lower()

    appt = re.search(r'\bappointment(?:\s*id)?\s*[:#]?\s*(\d+)\b', raw, re.IGNORECASE)
    if appt:
        out['appointment_id'] = appt.group(1)
        return out

    pid = re.search(r'\bpatient(?:\s*id)?\s*[:#]?\s*(\d+)\b', raw, re.IGNORECASE)
    if pid:
        out['patient_id'] = pid.group(1)
        return out

    if re.fullmatch(r'\d+', lower_raw):
        out['patient_id'] = lower_raw
        return out

    details_named = re.search(r'^\s*show\s+patient\s+details(?:\s+for)?\s+(.+)$', raw, re.IGNORECASE)
    if details_named:
        value = re.sub(r'\s+', ' ', details_named.group(1)).strip()
        if value and not re.fullmatch(r'\d+', value):
            out['patient_name'] = value
            return out

    lookup = _extract_patient_lookup(raw)
    if lookup.get('patient_id'):
        out['patient_id'] = str(lookup['patient_id'])
        return out
    if lookup.get('patient_name'):
        out['patient_name'] = str(lookup['patient_name']).strip()
        return out

    cleaned = re.sub(
        r'^\s*(?:show|search|find)?\s*(?:patient\s*details?|details\s*of)?\s*(?:patient)?\s*',
        '',
        raw,
        flags=re.IGNORECASE,
    ).strip()
    if cleaned and not re.fullmatch(r'\d+', cleaned):
        out['patient_name'] = cleaned
    return out


def _extract_prescription_patient_lookup(message: str) -> Dict[str, Optional[str]]:
    raw = str(message or '').strip()
    out: Dict[str, Optional[str]] = {'patient_id': None, 'patient_name': None}
    if not raw:
        return out
    low = raw.lower()

    pid_patterns = [
        r'\bpatient(?:\s*id)?\s*[:#]?\s*(\d+)\b',
        r'\bprescriptions?\s+(\d+)\b',
        r'\bmedicines?\s+(\d+)\b',
    ]
    for pat in pid_patterns:
        m = re.search(pat, raw, re.IGNORECASE)
        if m:
            out['patient_id'] = m.group(1)
            return out

    name_patterns = [
        r'^\s*(?:show|view)?\s*(?:my\s+)?prescriptions?\s*(?:for)?\s+(.+)$',
        r'^\s*(?:show|view)?\s*(?:my\s+)?medicines?\s*(?:for)?\s+(.+)$',
        r'^\s*show\s+prescription\s+for\s+(.+)$',
    ]
    for pat in name_patterns:
        m = re.search(pat, raw, re.IGNORECASE)
        if m:
            value = re.sub(r'\s+', ' ', m.group(1)).strip()
            if value:
                if re.fullmatch(r'\d+', value):
                    out['patient_id'] = value
                else:
                    out['patient_name'] = value
                return out

    fallback = _extract_doctor_patient_search_input(raw)
    if fallback.get('patient_id'):
        out['patient_id'] = str(fallback['patient_id']).strip()
        return out
    if fallback.get('patient_name'):
        out['patient_name'] = str(fallback['patient_name']).strip()
        return out

    if re.fullmatch(r'\d+', low):
        out['patient_id'] = low
        return out
    if re.fullmatch(r'[a-z][a-z\s]{1,80}', low):
        out['patient_name'] = re.sub(r'\s+', ' ', raw).strip()
    return out


def _extract_lab_request_lookup(message: str) -> Dict[str, Optional[str]]:
    raw = str(message or '').strip()
    out: Dict[str, Optional[str]] = {
        'test_name': None,
        'patient_name': None,
        'patient_id': None,
        'appointment_id': None,
    }
    if not raw:
        return out
    low = raw.lower()

    appointment_match = re.search(r'\bappointment(?:\s*id)?\s*[:#]?\s*(\d+)\b', raw, re.IGNORECASE)
    if appointment_match:
        out['appointment_id'] = appointment_match.group(1)
    patient_match = re.search(r'\bpatient(?:\s*id)?\s*[:#]?\s*(\d+)\b', raw, re.IGNORECASE)
    if patient_match:
        out['patient_id'] = patient_match.group(1)

    known_tests = ['CT scan', 'blood test', 'urine test', 'X-Ray', 'MRI', 'ECG', 'LFT', 'KFT', 'CBC']
    known_patterns = [
        (r'\bct\s*scan\b', 'CT scan'),
        (r'\bblood\s*test\b', 'blood test'),
        (r'\burine\s*test\b', 'urine test'),
        (r'\bx[\s-]?ray\b', 'X-Ray'),
        (r'\bmri\b', 'MRI'),
        (r'\becg\b', 'ECG'),
        (r'\blft\b', 'LFT'),
        (r'\bkft\b', 'KFT'),
        (r'\bcbc\b', 'CBC'),
    ]
    for pat, label in known_patterns:
        if re.search(pat, low, re.IGNORECASE):
            out['test_name'] = label
            break

    if not out['test_name']:
        m = re.search(r'\b(?:request|order)\s+(?:lab\s+|test\s+)?(.+?)(?:\s+for\b|$)', raw, re.IGNORECASE)
        if m:
            candidate = m.group(1).strip(' .,:;')
            candidate_low = candidate.lower()
            if candidate and candidate_low not in ('lab', 'test') and not candidate_low.startswith('for '):
                out['test_name'] = candidate.upper()

    for_match = re.search(r'\bfor\s+(.+)$', raw, re.IGNORECASE)
    if for_match:
        for_value = re.sub(r'\s+', ' ', for_match.group(1)).strip()
        pid = re.search(r'^patient(?:\s*id)?\s*[:#]?\s*(\d+)$', for_value, re.IGNORECASE)
        aid = re.search(r'^appointment(?:\s*id)?\s*[:#]?\s*(\d+)$', for_value, re.IGNORECASE)
        if pid:
            out['patient_id'] = pid.group(1)
        elif aid:
            out['appointment_id'] = aid.group(1)
        elif for_value and not re.fullmatch(r'\d+', for_value):
            out['patient_name'] = re.sub(r'^patient\s+', '', for_value, flags=re.IGNORECASE).strip()

    if not out['patient_name'] and not out['patient_id'] and not out['appointment_id']:
        patient_hint = _extract_doctor_patient_search_input(raw)
        if patient_hint.get('patient_id'):
            out['patient_id'] = str(patient_hint['patient_id']).strip()
        if patient_hint.get('appointment_id'):
            out['appointment_id'] = str(patient_hint['appointment_id']).strip()
        if patient_hint.get('patient_name') and not re.search(r'\b(request|order)\b', low, re.IGNORECASE):
            out['patient_name'] = str(patient_hint['patient_name']).strip()

    if out['test_name'] and out['test_name'].upper() in [t.upper() for t in known_tests]:
        # Preserve canonical known test casing.
        for t in known_tests:
            if out['test_name'].upper() == t.upper():
                out['test_name'] = t
                break
    return out


def _extract_report_patient_lookup(message: str) -> Dict[str, Optional[str]]:
    raw = str(message or '').strip()
    out: Dict[str, Optional[str]] = {'patient_id': None, 'patient_name': None}
    if not raw:
        return out
    low = raw.lower()

    pid_patterns = [
        r'\breport(?:s)?\s+(\d+)\b',
        r'\bpatient(?:\s*id)?\s*[:#]?\s*(\d+)\b',
    ]
    for pat in pid_patterns:
        m = re.search(pat, raw, re.IGNORECASE)
        if m:
            out['patient_id'] = m.group(1)
            return out

    name_patterns = [
        r'^\s*report(?:s)?\s+of\s+(.+)$',
        r'^\s*reports?\s+for\s+(.+)$',
        r'^\s*(?:show\s+)?(?:lab\s+)?report(?:s)?\s+for\s+(.+)$',
        r'^\s*(?:show\s+)?patient\s+report(?:s)?\s+for\s+(.+)$',
        r'^\s*(?:show\s+)?report(?:s)?\s+of\s+(.+)$',
    ]
    for pat in name_patterns:
        m = re.search(pat, raw, re.IGNORECASE)
        if m:
            value = re.sub(r'\s+', ' ', m.group(1)).strip()
            if value:
                if re.fullmatch(r'\d+', value):
                    out['patient_id'] = value
                else:
                    out['patient_name'] = value
                return out

    fallback = _extract_doctor_patient_search_input(raw)
    if fallback.get('patient_id'):
        out['patient_id'] = str(fallback['patient_id']).strip()
        return out
    if fallback.get('patient_name'):
        out['patient_name'] = str(fallback['patient_name']).strip()
        return out

    if re.fullmatch(r'\d+', low):
        out['patient_id'] = low
    return out


def _detect_intent(role: str, message: str) -> str:
    text = (message or '').lower().strip()
    if re.search(r'\b(hi|hello|hey|help)\b', text):
        return 'GREETING'
    if role == 'patient':
        if 'cancel' in text or 'remove my appointment' in text or 'cancel my booking' in text:
            return 'CANCEL_APPOINTMENT'
        if 'reschedule' in text:
            return 'RESCHEDULE_APPOINTMENT'
        if 'book' in text or 'consultation' in text or 'need doctor' in text:
            return 'BOOK_APPOINTMENT'
    if role == 'doctor':
        if re.search(r'\b(show\s+patient\s+details|patient\s+details|details\s+of\s+patient)\b', text):
            return 'VIEW_PATIENT_DETAILS'
        if re.search(r'\b(search\s+patient|find\s+patient|patient\s*id\s*\d+|show\s+patient\s+\d+)\b', text):
            return 'SEARCH_PATIENT'
        if re.search(r'\b(report\s+of|reports?\s+for|show\s+report|lab\s+report|patient\s+report|test\s+result|results?)\b', text):
            return 'VIEW_REPORTS'
        if re.search(r'\b(request|order)\b', text) and re.search(r'\b(lab|test|cbc|x[\s-]?ray|mri|ct|ecg|lft|kft|blood|urine)\b', text):
            return 'REQUEST_LAB'
        if 'update diagnosis' in text or 'add notes' in text or re.search(r'\bnotes?\b', text):
            return 'UPDATE_CONSULTATION'
        if re.search(r'\b(show|view)\s+(?:my\s+)?(?:prescriptions?|medicines?)\b', text):
            return 'VIEW_PRESCRIPTIONS'
        if ('block' in text and 'slot' in text) or ('open slot' in text):
            return 'UPDATE_AVAILABILITY'
        if 'emergency case' in text or 'critical patient' in text:
            return 'VIEW_EMERGENCY_CASES'
    if role == 'admin':
        if re.search(r'\b(show\s+latest\s+activities|latest\s+logs|recent\s+activity|show\s+recent\s+logs)\b', text):
            return 'LATEST_ACTIVITY_LOGS'
        if re.search(r'\b(logs?|activity|audit)\b', text) and re.search(r'\b(lab|inventory|appointment|bed)\b', text):
            return 'MODULE_BASED_LOGS'
        if any(p in text for p in ['show audit logs', 'audit logs', 'system logs', 'activity logs', 'logs history', 'today logs']) or re.search(r'\blogs?\s+for\b', text):
            return 'AUDIT_LOGS'
        if any(p in text for p in ['show system reports', 'system reports', 'view reports', 'admin reports', 'hospital reports']):
            return 'SYSTEM_REPORTS'
        if re.search(r'\b(add\s+user|create\s+user|register\s+user|add\s+new\s+user|create\s+new\s+account)\b', text):
            return 'ADD_USER'
        if re.search(r'\b(select|choose|pick)\s+supplier\b', text):
            return 'SELECT_SUPPLIER'
        if re.search(r'\b(place\s+order|confirm\s+order|order\s+all\s+low\s+stock)\b', text):
            return 'PLACE_ORDER'
        if re.search(r'\b(order\s+item|place\s+order\s+for|order\s+\d+\s*(?:units?|qty|quantity)\s+of|order\s+.+\s+from\s+.+)\b', text):
            return 'ORDER_ITEM'
        if 'order' in text and not re.search(r'\b(lab|test|cbc|x[\s-]?ray|mri|ct|ecg|lft|kft|blood|urine)\b', text):
            return 'ORDER_ITEM'
        if any(p in text for p in ['show lab reports', 'lab reports', 'view lab reports', 'get lab reports', 'show all reports', 'diagnostic reports']):
            return 'LAB_REPORTS'
        if re.search(r'^\s*(remove(?:\s+(?:a|the|new))?\s+bed|delete(?:\s+a)?\s+bed)\b', text):
            return 'REMOVE_BED'
        if re.search(r'^\s*(add(?:\s+a)?(?:\s+new)?\s+bed|create\s+bed|insert\s+bed)\b', text):
            return 'ADD_BED'
        if re.search(r'^\s*(add(?:\s+a)?(?:\s+new)?\s+doctor|create\s+doctor|register\s+doctor)\b', text):
            return 'ADD_DOCTOR'
        if re.search(r'\b(doctors?\s+available|available\s+doctors?)\b', text) or re.search(r'\bdoctors?\s+in\s+[a-z]', text):
            return 'FILTER_DOCTORS_BY_DEPARTMENT'
        if any(p in text for p in ['manage doctors', 'doctor management', 'show doctors', 'list doctors', 'view doctors', 'doctors list']):
            return 'MANAGE_DOCTORS'
        if any(p in text for p in ['manage patients', 'patient management', 'show patients', 'list patients', 'view patients', 'patients list']):
            return 'MANAGE_PATIENTS'
        if any(p in text for p in ['departments', 'show departments', 'list departments', 'view departments', 'department list']):
            return 'VIEW_DEPARTMENTS'
        if any(p in text for p in ['bed availability', 'beds status', 'show beds', 'list beds', 'view beds']):
            return 'BED_AVAILABILITY'
    if role == 'lab':
        if any(p in text for p in ['show lab audit logs', 'lab audit logs', 'show audit logs for lab']):
            return 'LAB_AUDIT_LOGS'
        if re.search(r'\b(update|set|change)\b.*\btest\b.*\bresult\b', text) or re.search(r'\b(update|set|change)\b.*\bresult\b.*\btest\b', text):
            return 'UPDATE_TEST_RESULT'
        if 'update' in text and 'test' in text and _extract_test_id(text):
            return 'UPDATE_TEST_RESULT'
        if any(p in text for p in ['update patient report', 'update report', 'modify report', 'edit report']):
            return 'UPDATE_REPORT'
        if any(p in text for p in ['reschedule lab slot', 'reschedule slot', 'change lab slot']):
            return 'RESCHEDULE_LAB_SLOT'
        if any(p in text for p in ['cancel lab slot', 'cancel slot booking', 'cancel lab appointment']):
            return 'CANCEL_LAB_SLOT'
        if (('lab slot' in text or 'lab appointment' in text) and (re.search(r'\bbook\b', text) or any(v in text for v in ['schedule', 'add', 'create']))) or any(p in text for p in ['book lab slot', 'book slot', 'book lab appointment', 'schedule lab slot']):
            return 'BOOK_LAB_SLOT'
        if any(p in text for p in ['available lab slots', 'view available slots', 'show available slots', 'available slots today', 'available slots tomorrow']):
            return 'VIEW_AVAILABLE_LAB_SLOTS'
        if any(p in text for p in ['booked lab slots', 'view booked slots', 'show booked slots', 'lab slot bookings']):
            return 'VIEW_BOOKED_LAB_SLOTS'
        if any(p in text for p in ['view packages', 'show packages', 'lab packages', 'available packages']):
            return 'VIEW_PACKAGES'
        if any(p in text for p in ['patient package requests', 'show package requests', 'view package requests']):
            return 'VIEW_PATIENT_PACKAGE_REQUESTS'
        if any(p in text for p in ['create package request', 'request package', 'book package', 'create test package']) or (
            'package' in text
            and any(v in text for v in ['create', 'book'])
            and not any(v in text for v in ['show', 'view', 'list'])
        ):
            return 'CREATE_PACKAGE_REQUEST'
        if any(p in text for p in ['show unread notifications', 'unread notifications', 'my unread alerts', 'new notifications', 'unread messages']):
            return 'UNREAD_NOTIFICATIONS'
        if any(p in text for p in ['list ready reports today', 'show completed reports today', 'reports ready today', 'delivered reports today']):
            return 'READY_REPORTS_TODAY'
        if any(p in text for p in ['show tests assigned to me', 'my assigned tests', 'my lab tests', 'tests for me', 'assigned lab requests']):
            return 'ASSIGNED_TESTS'
        if any(p in text for p in ['show today tests', 'today tests', 'lab tests today', 'show today lab requests', 'tests scheduled today']):
            return 'TODAY_TESTS'
        if any(p in text for p in ['show lab performance', 'lab performance', 'lab analytics', 'lab report stats', 'performance metrics']):
            return 'LAB_PERFORMANCE'
        if any(p in text for p in ['show delayed reports', 'delayed lab reports', 'overdue reports', 'pending delayed tests']):
            return 'DELAYED_REPORTS'
        if any(p in text for p in ['show urgent lab requests', 'urgent lab tests', 'urgent reports', 'high priority lab requests']):
            return 'URGENT_LAB_REQUESTS'
    if role == 'diagnostic':
        if any(p in text for p in ['reschedule lab slot', 'reschedule slot', 'change lab slot']):
            return 'RESCHEDULE_LAB_SLOT'
        if any(p in text for p in ['cancel lab slot', 'cancel slot booking', 'cancel lab appointment']):
            return 'CANCEL_LAB_SLOT'
        if (('lab slot' in text or 'lab appointment' in text) and (re.search(r'\bbook\b', text) or any(v in text for v in ['schedule', 'add', 'create']))) or any(p in text for p in ['book lab slot', 'book slot', 'book lab appointment', 'schedule lab slot']):
            return 'BOOK_LAB_SLOT'
        if any(p in text for p in ['available lab slots', 'view available slots', 'show available slots', 'available slots today', 'available slots tomorrow']):
            return 'VIEW_AVAILABLE_LAB_SLOTS'
        if any(p in text for p in ['booked lab slots', 'view booked slots', 'show booked slots', 'lab slot bookings']):
            return 'VIEW_BOOKED_LAB_SLOTS'
        if any(p in text for p in ['view packages', 'show packages', 'lab packages', 'available packages']):
            return 'VIEW_PACKAGES'
        if any(p in text for p in ['patient package requests', 'show package requests', 'view package requests']):
            return 'VIEW_PATIENT_PACKAGE_REQUESTS'
        if any(p in text for p in ['create package request', 'request package', 'book package', 'create test package']) or (
            'package' in text
            and any(v in text for v in ['create', 'book'])
            and not any(v in text for v in ['show', 'view', 'list'])
        ):
            return 'CREATE_PACKAGE_REQUEST'
    intents = {
        'patient': {
            'BOOK_APPOINTMENT': ['book appointment', 'book', 'need consultation', 'need consult', 'need doctor', 'consultation'],
            'SEARCH_DOCTORS': ['find doctor', 'search doctor'],
            'VIEW_APPOINTMENTS': ['my appointment', 'show appointment', 'upcoming', 'past'],
            'CANCEL_APPOINTMENT': ['cancel appointment', 'cancel my appointment', 'cancel my booking', 'remove my appointment'],
            'RESCHEDULE_APPOINTMENT': ['reschedule'],
            'VIEW_REPORTS': ['report'],
            'VIEW_HISTORY': ['history'],
            'VIEW_PRESCRIPTIONS': ['prescription', 'medicine'],
            'VIEW_NOTIFICATIONS': ['notification'],
        },
        'doctor': {
            'VIEW_TODAY_APPOINTMENTS': ['today appointment', 'my schedule today', 'schedule today'],
            'VIEW_ASSIGNED_PATIENTS': ['assigned patient', 'my patients'],
            'SEARCH_PATIENT': ['search patient', 'find patient', 'patient id'],
            'VIEW_PATIENT_DETAILS': ['patient details', 'show details of patient', 'details of patient'],
            'VIEW_PATIENT_HISTORY': ['patient history', 'medical history', 'history of patient', 'show medical history'],
            'UPDATE_CONSULTATION': ['consultation note', 'update consultation', 'consultation status'],
            'ADD_PRESCRIPTION': ['prescribe', 'add prescription', 'write prescription'],
            'VIEW_PRESCRIPTIONS': ['show prescription', 'view prescription', 'show prescriptions', 'view prescriptions', 'prescriptions for', 'prescriptions', 'show medicines', 'view medicines'],
            'REQUEST_LAB': ['request lab', 'request test', 'order blood test', 'order test'],
            'VIEW_LAB_STATUS': ['lab status', 'completed lab', 'lab reports', 'pending lab reports'],
            'VIEW_REPORTS': ['show report', 'report of', 'reports for', 'lab report', 'patient report', 'test result', 'results'],
            'UPDATE_AVAILABILITY': ['availability', 'shift'],
            'VIEW_EMERGENCY_CASES': ['emergency cases', 'critical patients', 'show emergency'],
            'VIEW_NOTIFICATIONS': ['notification'],
        },
        'admin': {
            'LATEST_ACTIVITY_LOGS': ['show latest activities', 'latest logs', 'recent activity', 'show recent logs'],
            'MODULE_BASED_LOGS': ['lab report logs', 'inventory logs', 'appointment logs', 'bed logs'],
            'AUDIT_LOGS': ['show audit logs', 'audit logs', 'system logs', 'activity logs', 'logs history', 'today logs', 'logs for'],
            'SYSTEM_REPORTS': ['show system reports', 'system reports', 'view reports', 'admin reports', 'hospital reports', 'analytics'],
            'ADD_USER': ['add user', 'create user', 'register user', 'add new user', 'create new account'],
            'ADD_DOCTOR': ['add doctor', 'add a doctor', 'add new doctor', 'add a new doctor', 'create doctor', 'register doctor'],
            'UPDATE_DOCTOR': ['update doctor'],
            'DELETE_DOCTOR': ['delete doctor', 'remove doctor'],
            'FILTER_DOCTORS_BY_DEPARTMENT': ['doctors available', 'available doctors', 'doctors in'],
            'MANAGE_DOCTORS': ['manage doctors', 'doctor management', 'show doctors', 'list doctors', 'view doctors', 'doctors list'],
            'ADD_PATIENT': ['add patient'],
            'UPDATE_PATIENT': ['update patient'],
            'DELETE_PATIENT': ['delete patient', 'remove patient'],
            'MANAGE_PATIENTS': ['manage patients', 'patient management', 'show patients', 'list patients', 'view patients', 'patients list'],
            'ADD_DEPARTMENT': ['add department'],
            'ADD_BED': ['add bed', 'add a bed', 'add new bed', 'add a new bed', 'create bed', 'insert bed'],
            'REMOVE_BED': ['remove bed', 'remove a bed', 'delete bed', 'delete a bed', 'remove new bed', 'remove the bed'],
            'VIEW_DEPARTMENTS': ['departments', 'department list', 'show departments', 'list departments', 'view departments'],
            'LAB_REPORTS': ['show lab reports', 'lab reports', 'view lab reports', 'get lab reports', 'show all reports', 'diagnostic reports'],
            'VIEW_APPOINTMENTS': ['appointments'],
            'APPROVE_APPOINTMENT': ['approve appointment'],
            'CANCEL_APPOINTMENT': ['cancel appointment'],
            'RESCHEDULE_APPOINTMENT': ['reschedule appointment'],
            'BED_AVAILABILITY': ['bed availability', 'show beds', 'list beds', 'beds'],
            'VIEW_PATIENT_HISTORY': ['patient history'],
            'VIEW_DOCTOR_WORKLOAD': ['doctor workload'],
            'VIEW_SYSTEM_ANALYTICS': ['analytics', 'system statistics'],
            'VIEW_LOW_STOCK': ['low stock'],
            'MANAGE_INVENTORY': ['inventory', 'stock', 'supplier'],
            'SELECT_SUPPLIER': ['select supplier', 'choose supplier', 'pick supplier'],
            'PLACE_ORDER': ['place order', 'confirm order', 'order all low stock'],
            'ORDER_ITEM': ['order item', 'place order for', 'order units of'],
            'VIEW_NOTIFICATIONS': ['notification'],
        },
        'lab': {
            'LAB_AUDIT_LOGS': ['show lab audit logs', 'lab audit logs', 'show audit logs for lab'],
            'PENDING_TESTS': ['show pending lab tests', 'pending lab tests', 'pending tests'],
            'URGENT_LAB_REQUESTS': ['show urgent lab requests', 'urgent lab tests', 'urgent reports', 'high priority lab requests'],
            'DELAYED_REPORTS': ['show delayed reports', 'delayed lab reports', 'overdue reports', 'pending delayed tests'],
            'TODAY_TESTS': ['show today tests', 'today tests', 'lab tests today', 'show today lab requests', 'tests scheduled today'],
            'ASSIGNED_TESTS': ['show tests assigned to me', 'my assigned tests', 'my lab tests', 'tests for me', 'assigned lab requests'],
            'READY_REPORTS_TODAY': ['list ready reports today', 'show completed reports today', 'reports ready today', 'delivered reports today'],
            'UPDATE_REPORT': ['update patient report', 'update report', 'modify report', 'edit report'],
            'UPDATE_TEST_RESULT': ['update test', 'update result for', 'set result', 'change result of'],
            'BOOK_LAB_SLOT': ['book lab slot', 'book slot', 'book lab appointment', 'schedule lab slot'],
            'VIEW_AVAILABLE_LAB_SLOTS': ['available lab slots', 'view available slots', 'show available slots'],
            'VIEW_BOOKED_LAB_SLOTS': ['booked lab slots', 'view booked slots', 'show booked slots'],
            'RESCHEDULE_LAB_SLOT': ['reschedule lab slot', 'reschedule slot', 'change lab slot'],
            'CANCEL_LAB_SLOT': ['cancel lab slot', 'cancel slot booking', 'cancel lab appointment'],
            'CREATE_PACKAGE_REQUEST': ['create package request', 'request package', 'book package', 'create test package'],
            'VIEW_PACKAGES': ['view packages', 'show packages', 'lab packages', 'available packages'],
            'VIEW_PATIENT_PACKAGE_REQUESTS': ['patient package requests', 'show package requests', 'view package requests'],
            'UNREAD_NOTIFICATIONS': ['show unread notifications', 'unread notifications', 'my unread alerts', 'new notifications', 'unread messages'],
            'VIEW_PENDING_TESTS': ['pending tests', 'pending lab'],
            'VIEW_COMPLETED_TESTS': ['completed tests', 'completed lab'],
            'LAB_PERFORMANCE': ['show lab performance', 'lab performance', 'lab analytics', 'lab report stats', 'performance metrics'],
            'SEARCH_TESTS': ['search test'],
            'UPDATE_TEST_STATUS': ['update test status'],
            'UPLOAD_RESULT': ['upload result'],
            'MARK_REPORT_READY': ['mark report ready'],
            'GENERATE_REPORT': ['generate report', 'report pdf'],
            'NOTIFY_USERS': ['notify'],
        },
        'patient_flow': {
            'QUEUE_STATUS': ['queue status', 'waiting'],
            'BED_AVAILABILITY': ['bed availability', 'beds'],
            'MOVE_PATIENT': ['move patient', 'transition patient'],
            'FLOW_ALERTS': ['flow alerts', 'queue alerts'],
        },
        'diagnostic': {
            'BOOK_LAB_SLOT': ['book lab slot', 'book slot', 'book lab appointment', 'schedule lab slot'],
            'VIEW_AVAILABLE_LAB_SLOTS': ['available lab slots', 'view available slots', 'show available slots'],
            'VIEW_BOOKED_LAB_SLOTS': ['booked lab slots', 'view booked slots', 'show booked slots'],
            'RESCHEDULE_LAB_SLOT': ['reschedule lab slot', 'reschedule slot', 'change lab slot'],
            'CANCEL_LAB_SLOT': ['cancel lab slot', 'cancel slot booking', 'cancel lab appointment'],
            'CREATE_PACKAGE_REQUEST': ['create package request', 'request package', 'book package', 'create test package'],
            'VIEW_PACKAGES': ['view packages', 'show packages', 'lab packages', 'available packages'],
            'VIEW_PATIENT_PACKAGE_REQUESTS': ['patient package requests', 'show package requests', 'view package requests'],
            'DIAGNOSTIC_SUMMARY': ['diagnostic summary', 'summary'],
            'CRITICAL_ALERTS': ['critical alerts', 'critical result'],
            'RESULT_TRENDS': ['result trends', 'trends'],
            'PATIENT_DIAGNOSTIC_HISTORY': ['diagnostic history', 'patient history'],
        },
    }
    for key, pats in intents.get(role, {}).items():
        if any(p in text for p in pats):
            return key
    return 'UNKNOWN'


def _load_ctx(conn, role: str, user_id: int) -> Dict[str, Any]:
    row = conn.execute('SELECT context_json FROM chatbot_logs WHERE role = ? AND user_id = ? ORDER BY id DESC LIMIT 1', (role, user_id)).fetchone()
    if not row:
        return {}
    try:
        return json.loads(row['context_json'] or '{}')
    except Exception:
        return {}


def _save_ctx(conn, role: str, user_id: int, ctx: Dict[str, Any]) -> None:
    conn.execute('INSERT INTO chatbot_logs(role, user_id, context_json, created_at, updated_at) VALUES(?,?,?,?,?)', (role, user_id, json.dumps(ctx), _now(), _now()))


def _clear_ctx(conn, role: str, user_id: int) -> None:
    conn.execute('DELETE FROM chatbot_logs WHERE role = ? AND user_id = ?', (role, user_id))


def _persist_ctx(conn, role: str, user_id: int, current_ctx: Dict[str, Any], updates: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(current_ctx or {})
    merged.update(updates or {})
    _save_ctx(conn, role, user_id, merged)
    return merged


def _slot_is_upcoming(slot_date: str, slot_time: str) -> bool:
    try:
        return datetime.fromisoformat(f'{slot_date} {slot_time}') >= datetime.now()
    except Exception:
        return False


def _mark_slot_status(conn, doctor_id: int, slot_date: str, slot_time: str, slot_status: str) -> None:
    conn.execute(
        '''
        INSERT INTO doctor_slots(doctor_id, slot_date, slot_time, slot_status, created_at, updated_at)
        VALUES(?,?,?,?,?,?)
        ON CONFLICT(doctor_id, slot_date, slot_time)
        DO UPDATE SET slot_status = excluded.slot_status, updated_at = excluded.updated_at
        ''',
        (doctor_id, slot_date, slot_time, slot_status, _now(), _now()),
    )


def _ensure_future_slots_for_doctor(conn, doctor_id: int, days: int = 7) -> None:
    doctor_id = int(doctor_id)
    doctor = conn.execute(
        'SELECT id, shift_start, shift_end FROM doctors WHERE id = ?',
        (doctor_id,),
    ).fetchone()
    if not doctor:
        return

    has_future = conn.execute(
        '''
        SELECT 1
        FROM doctor_slots
        WHERE doctor_id = ?
          AND slot_date >= date('now', 'localtime')
          AND lower(coalesce(slot_status, 'available')) = 'available'
        LIMIT 1
        ''',
        (doctor_id,),
    ).fetchone()
    if has_future:
        return

    try:
        shift_start = datetime.strptime(str(doctor['shift_start'] or '09:00')[:5], '%H:%M').time()
        shift_end = datetime.strptime(str(doctor['shift_end'] or '17:00')[:5], '%H:%M').time()
    except ValueError:
        shift_start = datetime.strptime('09:00', '%H:%M').time()
        shift_end = datetime.strptime('17:00', '%H:%M').time()

    for day in range(1, days + 1):
        slot_date = (datetime.now().date() + timedelta(days=day)).isoformat()
        for slot_time in ['10:00', '11:30', '14:00', '16:00']:
            slot_clock = datetime.strptime(slot_time, '%H:%M').time()
            if shift_start <= slot_clock < shift_end:
                _mark_slot_status(conn, doctor_id, slot_date, slot_time, 'Available')


def _ordinal_to_index(text: str) -> Optional[int]:
    text = (text or '').lower()
    mapping = {
        'first': 0,
        'second': 1,
        'third': 2,
        'fourth': 3,
        'fifth': 4,
        '1st': 0,
        '2nd': 1,
        '3rd': 2,
        '4th': 3,
        '5th': 4,
    }
    for k, v in mapping.items():
        if k in text:
            return v
    m = re.search(r'\b(\d+)\b', text)
    if m:
        n = int(m.group(1))
        if n > 0:
            return n - 1
    return None


def _extract_row_index(text: str) -> Optional[int]:
    raw = (text or '').strip().lower()
    m = re.search(r'\b(?:row|option|number|no\.?|#)\s*(\d+)\b', raw)
    if m:
        n = int(m.group(1))
        return n - 1 if n > 0 else None
    ord_idx = _ordinal_to_index(raw)
    if ord_idx is not None:
        return ord_idx
    if re.fullmatch(r'\d+', raw):
        n = int(raw)
        return n - 1 if n > 0 else None
    return None


def _norm_text(value: str) -> str:
    return re.sub(r'[^a-z0-9]+', '', (value or '').lower())


def _normalize_doctor_name(name: str) -> str:
    raw = (name or '').strip()
    if not raw:
        return 'Dr.'
    raw = re.sub(r'^(?:dr\.?\s*)+', '', raw, flags=re.IGNORECASE).strip()
    return f'Dr. {raw}' if raw else 'Dr.'


def _format_time_for_ui(time_hm: str) -> str:
    return format_time_12hr(time_hm)


def _report_download_url(file_path: str) -> str:
    raw = str(file_path or '').strip()
    if not raw:
        return ''
    if raw.startswith('/static/reports/'):
        return raw
    filename = re.split(r'[\\/]+', raw)[-1].strip()
    if not filename:
        return ''
    return f"/static/reports/{filename}"


def _report_download_payload(file_path: str) -> Dict[str, str]:
    original = str(file_path or '').strip()
    if not original:
        logger.info('report path normalize original_download_path=%s converted_download_url=%s', original, None)
        return {'status': 'not_ready', 'download_url': '', 'message': 'Report is not ready yet. Please check later.'}
    converted = _report_download_url(original)
    filename = converted.split('/')[-1] if converted else ''
    static_candidate = os.path.join(BASE_DIR, 'static', 'reports', filename) if filename else ''
    exists = os.path.exists(original) or (static_candidate and os.path.exists(static_candidate))
    logger.info('report path normalize original_download_path=%s converted_download_url=%s', original, converted)
    if exists and converted:
        return {'status': 'ready', 'download_url': converted, 'message': ''}
    return {'status': 'missing', 'download_url': '', 'message': 'Report file not found. Please contact lab staff.'}


def _table_columns(conn, table_name: str) -> set[str]:
    try:
        rows = conn.execute(f'PRAGMA table_info({table_name})').fetchall()
        return {str(r['name']).lower() for r in rows if r and 'name' in r.keys()}
    except Exception:
        return set()


def _resolve_department(conn, message: str) -> Optional[Dict[str, Any]]:
    departments = conn.execute('SELECT id, name FROM departments ORDER BY name').fetchall()
    if not departments:
        return None
    did = _extract_id(message)
    if did:
        found = next((d for d in departments if int(d['id']) == int(did)), None)
        if found:
            return dict(found)
    token = _norm_text(message)
    if token:
        exact = next((d for d in departments if _norm_text(d['name']) == token), None)
        if exact:
            return dict(exact)
        partial = next(
            (
                d for d in departments
                if len(_norm_text(d['name'])) > 3
                and (token in _norm_text(d['name']) or _norm_text(d['name']) in token)
            ),
            None,
        )
        if partial:
            return dict(partial)
    return None


def _resolve_department_by_name(conn, message: str) -> Optional[Dict[str, Any]]:
    departments = conn.execute('SELECT id, name FROM departments ORDER BY name').fetchall()
    token = _norm_text(message)
    if not token:
        return None
    exact = next((d for d in departments if _norm_text(d['name']) == token), None)
    if exact:
        return dict(exact)
    partial = next(
        (
            d for d in departments
            if len(_norm_text(d['name'])) > 3
            and (token in _norm_text(d['name']) or _norm_text(d['name']) in token)
        ),
        None,
    )
    return dict(partial) if partial else None


def _department_from_symptoms(conn, message: str) -> Optional[Dict[str, Any]]:
    text = (message or '').lower()
    symptom_map = {
        'General Medicine': ['fever', 'cold', 'cough'],
        'Cardiology': ['chest pain', 'heart pain'],
        'Dermatology': ['skin rash', 'acne', 'rash'],
        'Neurology': ['headache', 'seizure'],
        'Gastroenterology': ['stomach pain'],
        'Orthopedics': ['bone pain', 'fracture'],
        'Pediatrics': ['child fever', 'baby fever', 'kid fever'],
    }
    selected_name = None
    for dep_name, keys in symptom_map.items():
        if any(k in text for k in keys):
            selected_name = dep_name
            break
    if not selected_name:
        return None
    row = conn.execute(
        'SELECT id, name FROM departments WHERE lower(name) = ? OR lower(name) LIKE ? LIMIT 1',
        (selected_name.lower(), f"%{selected_name.lower()}%"),
    ).fetchone()
    return dict(row) if row else None


def _future_slots_for_doctor(conn, doctor_id: int, days: int = 14, max_rows: Optional[int] = 40) -> List[Dict[str, Any]]:
    doctor_id = int(doctor_id)
    _ensure_future_slots_for_doctor(conn, doctor_id)
    out: List[Dict[str, Any]] = []
    slot_cols = _table_columns(conn, 'doctor_slots')
    if {'doctor_id', 'slot_date', 'slot_time'}.issubset(slot_cols):
        status_col = 'slot_status' if 'slot_status' in slot_cols else ('status' if 'status' in slot_cols else None)
        status_sql = f"AND lower(coalesce({status_col}, 'available')) = 'available'" if status_col else ''
        limit_sql = 'LIMIT ?' if max_rows else ''
        params: tuple[Any, ...] = (doctor_id, int(max_rows)) if max_rows else (doctor_id,)
        rows = conn.execute(
            f'''
            SELECT id AS slot_id, slot_date, slot_time
            FROM doctor_slots
            WHERE doctor_id = ?
              {status_sql}
              AND slot_date >= date('now', 'localtime')
              AND datetime(slot_date || ' ' || substr(slot_time, 1, 5)) > datetime('now', 'localtime')
            ORDER BY slot_date, slot_time
            {limit_sql}
            ''',
            params,
        ).fetchall()
        out = [{'slot_id': int(r['slot_id']), 'date': r['slot_date'], 'time': str(r['slot_time'])[:5]} for r in rows]
        logger.info('patient_booking slots query doctor_id=%s count=%s source=doctor_slots', doctor_id, len(out))
        if out:
            return out

    for i in range(days + 1):
        date_iso = (datetime.now().date() + timedelta(days=i)).isoformat()
        for slot_time in _patient_slots(conn, doctor_id, date_iso):
            out.append({'slot_id': len(out) + 1, 'date': date_iso, 'time': slot_time})
            if max_rows and len(out) >= max_rows:
                logger.info('patient_booking slots query doctor_id=%s count=%s source=generated', doctor_id, len(out))
                return out
    logger.info('patient_booking slots query doctor_id=%s count=%s source=generated', doctor_id, len(out))
    return out


def _doctors_for_department_with_slots(conn, department: Dict[str, Any], limit: int = 20) -> List[Dict[str, Any]]:
    dept_id = int(department['id'])
    dept_name = str(department['name'] or '').strip()
    doctor_cols = _table_columns(conn, 'doctors')
    active_sql = ''
    params_id: List[Any] = [dept_id]
    params_name: List[Any] = [dept_name]
    if 'status' in doctor_cols:
        active_sql = "AND lower(trim(status)) = 'active'"
    elif 'is_active' in doctor_cols:
        active_sql = 'AND is_active = 1'
    elif 'availability_status' in doctor_cols:
        active_sql = "AND lower(trim(availability_status)) = 'available'"
    rows = conn.execute(
        f'''
        SELECT id, full_name, department, specialization, shift_start, shift_end
        FROM doctors
        WHERE department_id = ?
          {active_sql}
        ORDER BY full_name
        ''',
        params_id,
    ).fetchall()
    if not rows:
        rows = conn.execute(
            f'''
            SELECT id, full_name, department, specialization, shift_start, shift_end
            FROM doctors
            WHERE lower(trim(department)) = lower(trim(?))
              {active_sql}
            ORDER BY full_name
            ''',
            params_name,
        ).fetchall()
    doctors: List[Dict[str, Any]] = []
    for r in rows:
        slots = _future_slots_for_doctor(conn, int(r['id']), days=14, max_rows=1)
        if not slots:
            continue
        doctors.append(
            {
                'id': int(r['id']),
                'doctor_name': _normalize_doctor_name(r['full_name']),
                'department': r['department'],
                'specialization': r['specialization'] or '-',
                'shift': f"{r['shift_start']}-{r['shift_end']}",
            }
        )
        if len(doctors) >= limit:
            break
    logger.info(
        'patient_booking doctor query selected_department=%s department_id=%s result_count=%s',
        dept_name,
        dept_id,
        len(doctors),
    )
    return doctors

def _patient_slots(conn, doctor_id: int, date_iso: str) -> List[str]:
    doc = conn.execute('SELECT shift_start, shift_end FROM doctors WHERE id = ?', (doctor_id,)).fetchone()
    if not doc:
        return []
    start = datetime.strptime(f"{date_iso} {doc['shift_start']}", '%Y-%m-%d %H:%M')
    end = datetime.strptime(f"{date_iso} {doc['shift_end']}", '%Y-%m-%d %H:%M')
    booked = {
        r['appointment_time']
        for r in conn.execute(
            "SELECT appointment_time FROM appointments WHERE doctor_id = ? AND appointment_date = ? AND lower(status) IN ('booked','rescheduled','approved','pending')",
            (doctor_id, date_iso),
        ).fetchall()
    }
    slots = []
    cur = start
    while cur < end:
        t = cur.strftime('%H:%M')
        if t not in booked and cur > datetime.now():
            slots.append(t)
        cur += timedelta(minutes=30)
    return slots


def _book_patient_slot(conn, patient_row, doctor_id: int, date_iso: str, time_hm: str) -> Dict[str, Any]:
    if not _slot_is_upcoming(date_iso, time_hm):
        return {'success': False, 'message': 'Selected slot is no longer in the future.', 'code': 'past_slot'}

    doc = conn.execute(
        'SELECT id, full_name, department, department_id FROM doctors WHERE id = ?',
        (int(doctor_id),),
    ).fetchone()
    if not doc:
        return {'success': False, 'message': 'Selected doctor is not available anymore.', 'code': 'doctor_missing'}

    duplicate = conn.execute(
        '''
        SELECT id
        FROM appointments
        WHERE patient_id = ?
          AND doctor_id = ?
          AND appointment_date = ?
          AND appointment_time = ?
          AND lower(status) IN ('booked','rescheduled','approved','pending')
        LIMIT 1
        ''',
        (patient_row['id'], int(doctor_id), date_iso, time_hm),
    ).fetchone()
    if duplicate:
        return {
            'success': False,
            'message': f'You already have an active booking for this slot (appointment #{duplicate["id"]}).',
            'code': 'duplicate_patient_slot',
        }

    conn.execute('SAVEPOINT book_slot')
    try:
        conflict = conn.execute(
            '''
            SELECT id
            FROM appointments
            WHERE doctor_id = ?
              AND appointment_date = ?
              AND appointment_time = ?
              AND lower(status) IN ('booked','rescheduled','approved','pending')
            LIMIT 1
            ''',
            (int(doctor_id), date_iso, time_hm),
        ).fetchone()
        if conflict:
            conn.execute('ROLLBACK TO SAVEPOINT book_slot')
            conn.execute('RELEASE SAVEPOINT book_slot')
            return {'success': False, 'message': 'Slot is no longer available.', 'code': 'slot_taken'}

        token = conn.execute(
            'SELECT COALESCE(MAX(token_number),0)+1 FROM appointments WHERE appointment_date = ? AND doctor_id = ?',
            (date_iso, int(doctor_id)),
        ).fetchone()[0]
        appointment_code = f"APT-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:8].upper()}"
        conn.execute(
            'INSERT INTO appointments(appointment_id,patient_id,patient_name,doctor_id,doctor_name,department_id,department,appointment_date,appointment_time,token_number,status,visit_type,reason_for_visit,notes,booking_source,ai_insight,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (
                appointment_code,
                patient_row['id'],
                patient_row['full_name'],
                doc['id'],
                doc['full_name'],
                doc['department_id'],
                doc['department'],
                date_iso,
                time_hm,
                token,
                'Booked',
                'OPD',
                'Booked via chatbot',
                '',
                'chatbot',
                'Booked via standardized chatbot',
                _now(),
            ),
        )
        appointment_pk = conn.execute('SELECT last_insert_rowid()').fetchone()[0]
        _mark_slot_status(conn, int(doctor_id), date_iso, time_hm, 'Booked')
        conn.execute(
            'INSERT INTO notifications(patient_id,doctor_id,category,title,message,is_read,created_at,notification_type,priority) VALUES(?,?,?,?,?,?,?,?,?)',
            (patient_row['id'], int(doctor_id), 'appointment', 'Appointment booked', f"Booked with {_normalize_doctor_name(doc['full_name'])} on {date_iso} at {_format_time_for_ui(time_hm)}", 0, _now(), 'appointment', 'Normal'),
        )
        conn.execute(
            'INSERT INTO notifications(audience_role,doctor_id,category,title,message,is_read,created_at,notification_type,priority) VALUES(?,?,?,?,?,?,?,?,?)',
            ('Administrator', int(doctor_id), 'appointment', 'Appointment booked', f"{patient_row['full_name']} booked with {_normalize_doctor_name(doc['full_name'])} on {date_iso} at {_format_time_for_ui(time_hm)}", 0, _now(), 'appointment', 'Normal'),
        )
        conn.execute('RELEASE SAVEPOINT book_slot')
        return {
            'success': True,
            'appointment_pk': appointment_pk,
            'doctor_name': _normalize_doctor_name(doc['full_name']),
            'department': doc['department'],
            'date': date_iso,
            'time': time_hm,
        }
    except Exception:
        conn.execute('ROLLBACK TO SAVEPOINT book_slot')
        conn.execute('RELEASE SAVEPOINT book_slot')
        raise


def _handle_patient(conn, user_id: int, message: str, intent: str):
    p = conn.execute('SELECT * FROM patients WHERE user_id = ?', (user_id,)).fetchone()
    if not p:
        return _response(False, 'Patient profile not found.')

    ctx = _load_ctx(conn, 'patient', user_id)
    low = (message or '').strip().lower()
    pre_booking_active = (
        intent == 'BOOK_APPOINTMENT'
        or bool(ctx.get('booking_flow'))
        or ctx.get('active') == 'BOOK_APPOINTMENT'
    )
    cancel_terms = {'cancel', 'stop', 'exit', 'back'}
    patient_interrupt_intents = {
        'VIEW_APPOINTMENTS',
        'VIEW_REPORTS',
        'VIEW_HISTORY',
        'VIEW_PRESCRIPTIONS',
        'BOOK_APPOINTMENT',
        'SEARCH_DOCTORS',
    }

    if ctx.get('active') == 'CANCEL_APPOINTMENT' and intent == 'UNKNOWN':
        intent = 'CANCEL_APPOINTMENT'
    if intent == 'GREETING':
        if pre_booking_active and ctx.get('selected_department') and not ctx.get('selected_doctor'):
            return _response(
                True,
                'Please select a valid doctor using row number, doctor ID, or doctor name. Type cancel to stop booking.',
                'text',
                requires_input=True,
                next_action='BOOK_APPOINTMENT',
                missing_fields=['doctor_selection'],
            )
        return _response(True, 'Hello. I can help book, view, cancel, and reschedule appointments, plus reports/history/prescriptions.')

    booking_active = (
        intent == 'BOOK_APPOINTMENT'
        or bool(ctx.get('booking_flow'))
        or ctx.get('active') == 'BOOK_APPOINTMENT'
    )

    # Patient-only booking controls: cancel/stop/back and intent handoff.
    if booking_active and low in cancel_terms:
        _persist_ctx(
            conn,
            'patient',
            user_id,
            ctx,
            {
                'booking_flow': False,
                'active': None,
                'selected_department': None,
                'selected_doctor': None,
                'selected_slot': None,
                'available_doctors': [],
                'available_slots': [],
                'awaiting_confirmation': False,
            },
        )
        return _response(True, 'Booking flow cancelled. You can start again anytime.', 'confirmation')

    if booking_active and (
        intent in patient_interrupt_intents
        or low in {'help', 'show my appointments', 'view reports', 'medical history', 'prescription'}
    ) and intent != 'BOOK_APPOINTMENT':
        ctx = _persist_ctx(
            conn,
            'patient',
            user_id,
            ctx,
            {
                'booking_flow': False,
                'active': None,
                'selected_department': None,
                'selected_doctor': None,
                'selected_slot': None,
                'available_doctors': [],
                'available_slots': [],
                'awaiting_confirmation': False,
            },
        )

    if booking_active:
        # Backward compatibility for stale contexts from old confirmation flow.
        if ctx.get('awaiting_confirmation'):
            selected_doctor = ctx.get('selected_doctor') or {}
            selected_slot = ctx.get('selected_slot') or {}
            if low in ('no', 'n', 'cancel'):
                _persist_ctx(
                    conn,
                    'patient',
                    user_id,
                    ctx,
                    {'booking_flow': False, 'active': None, 'selected_slot': None, 'awaiting_confirmation': False, 'available_slots': []},
                )
                return _response(True, 'Booking cancelled. No appointment was created.', 'confirmation')
            if low in ('yes', 'y', 'confirm', 'ok') and selected_doctor.get('doctor_id') and selected_slot.get('date') and selected_slot.get('time'):
                out = _book_patient_slot(conn, p, int(selected_doctor['doctor_id']), selected_slot['date'], selected_slot['time'])
                if not out.get('success'):
                    if out.get('code') == 'slot_taken':
                        refreshed = _future_slots_for_doctor(conn, int(selected_doctor['doctor_id']), days=14, max_rows=40)
                        _persist_ctx(conn, 'patient', user_id, ctx, {'awaiting_confirmation': False, 'selected_slot': None, 'available_slots': refreshed, 'booking_flow': True, 'active': 'BOOK_APPOINTMENT'})
                        return _response(
                            False,
                            'Selected slot is no longer available. Please pick from the refreshed slots.',
                            'table',
                            table=_table(['row', 'slot_id', 'doctor', 'date', 'time', 'status'], [[i + 1, s.get('slot_id', i + 1), selected_doctor.get('doctor_name', '-'), s['date'], _format_time_for_ui(s['time']), 'Available'] for i, s in enumerate(refreshed)]),
                            requires_input=True,
                            next_action='BOOK_APPOINTMENT',
                            missing_fields=['slot_selection'],
                            quick_replies=[str(i + 1) for i in range(min(len(refreshed), 8))],
                        )
                    return _response(False, out.get('message', 'Unable to book appointment.'))
                _persist_ctx(conn, 'patient', user_id, ctx, {'booking_flow': False, 'active': None, 'selected_department': None, 'selected_doctor': None, 'selected_slot': None, 'available_doctors': [], 'available_slots': [], 'awaiting_confirmation': False, 'last_doctor_id': int(selected_doctor['doctor_id']), 'last_department': out['department'], 'last_date': out['date']})
                return _response(
                    True,
                    'Your appointment has been booked successfully.',
                    'table',
                    table=_table(['appointment_id', 'doctor', 'department', 'date', 'time', 'status'], [[out['appointment_pk'], out['doctor_name'], out['department'], out['date'], _format_time_for_ui(out['time']), 'Booked']]),
                    updated_dashboard=True,
                    reply='Your appointment has been booked successfully.',
                )
            return _response(
                True,
                'Please reply yes to confirm this appointment, or no to cancel.',
                'text',
                requires_input=True,
                next_action='BOOK_APPOINTMENT',
                missing_fields=['confirmation'],
                quick_replies=['yes', 'no'],
            )

        current_dep = ctx.get('selected_department') or {}
        if not isinstance(current_dep, dict):
            current_dep = {}
        parsed_dep = _resolve_department(conn, message) if not current_dep else _resolve_department_by_name(conn, message)
        symptom_dep = _department_from_symptoms(conn, message) if not parsed_dep else None
        requested_dep = parsed_dep or symptom_dep
        if requested_dep:
            requested = {'department_id': int(requested_dep['id']), 'department_name': requested_dep['name']}
            if int(current_dep.get('department_id') or 0) != requested['department_id']:
                ctx = _persist_ctx(
                    conn,
                    'patient',
                    user_id,
                    ctx,
                    {
                        'booking_flow': True,
                        'active': 'BOOK_APPOINTMENT',
                        'selected_department': requested,
                        'selected_doctor': None,
                        'selected_slot': None,
                        'available_doctors': [],
                        'available_slots': [],
                        'awaiting_confirmation': False,
                    },
                )
            selected_department = requested
            logger.info(
                'patient_booking selected department=%s department_id=%s',
                selected_department['department_name'],
                selected_department['department_id'],
            )
            doctors = _doctors_for_department_with_slots(
                conn,
                {'id': selected_department['department_id'], 'name': selected_department['department_name']},
                limit=20,
            )
            if not doctors:
                return _response(False, f"No doctors with future available slots found in {selected_department['department_name']}.")
            ctx = _persist_ctx(conn, 'patient', user_id, ctx, {'available_doctors': doctors, 'selected_doctor': None, 'selected_slot': None, 'available_slots': []})
            msg = (
                f"Based on your symptoms, {selected_department['department_name']} is recommended. Please select a doctor."
                if symptom_dep is not None and parsed_dep is None
                else f"Please select a doctor from {selected_department['department_name']}."
            )
            return _response(
                True,
                msg,
                'table',
                table=_table(
                    ['row', 'doctor_id', 'doctor_name', 'department', 'specialization', 'shift'],
                    [[i + 1, d['id'], d['doctor_name'], d['department'], d['specialization'], d['shift']] for i, d in enumerate(doctors)],
                ),
                requires_input=True,
                next_action='BOOK_APPOINTMENT',
                missing_fields=['doctor_selection'],
            )

        selected_department = ctx.get('selected_department')
        if not selected_department:
            if not requested_dep:
                departments = conn.execute('SELECT id, name FROM departments ORDER BY name').fetchall()
                _persist_ctx(
                    conn,
                    'patient',
                    user_id,
                    ctx,
                    {'booking_flow': True, 'active': 'BOOK_APPOINTMENT'},
                )
                return _response(
                    True,
                    'Please choose a department or tell me your symptoms.',
                    'table',
                    table=_table(['department_id', 'department_name'], [[d['id'], d['name']] for d in departments]),
                    requires_input=True,
                    next_action='BOOK_APPOINTMENT',
                    missing_fields=['department_or_symptoms'],
                )
            # requested_dep path already handled above.

        selected_doctor = ctx.get('selected_doctor')
        if not selected_doctor:
            available_doctors = ctx.get('available_doctors') or _doctors_for_department_with_slots(
                conn,
                {'id': selected_department['department_id'], 'name': selected_department['department_name']},
                limit=20,
            )
            doctor_by_id = None
            doc_id_hint = _extract_doctor_id(message)
            if doc_id_hint:
                doctor_by_id = next((d for d in available_doctors if int(d['id']) == int(doc_id_hint)), None)
            if not doctor_by_id and re.fullmatch(r'\s*\d+\s*', message):
                v = int(message.strip())
                doctor_by_id = next((d for d in available_doctors if int(d['id']) == v), None)
            selected = doctor_by_id
            if not selected:
                idx = _extract_row_index(message)
                if idx is not None and 0 <= idx < len(available_doctors):
                    selected = available_doctors[idx]
            if not selected:
                token = _norm_text(message)
                if token:
                    selected = next((d for d in available_doctors if token in _norm_text(d['doctor_name'])), None)
            if not selected:
                return _response(
                    True,
                    'Please select a valid doctor using row number, doctor ID, or doctor name. Type cancel to stop booking.',
                    'text',
                    requires_input=True,
                    next_action='BOOK_APPOINTMENT',
                    missing_fields=['doctor_selection'],
                )
            doctor_dep_row = conn.execute('SELECT department_id FROM doctors WHERE id = ?', (int(selected['id']),)).fetchone()
            if not doctor_dep_row or int(doctor_dep_row['department_id'] or 0) != int(selected_department['department_id']):
                return _response(False, 'Invalid doctor selection for selected department.')
            selected_doctor = {
                'doctor_id': int(selected['id']),
                'doctor_name': _normalize_doctor_name(selected['doctor_name']),
                'department': selected['department'],
            }
            logger.info(
                'patient_booking selected doctor=%s doctor_id=%s department_id=%s',
                selected_doctor['doctor_name'],
                selected_doctor['doctor_id'],
                selected_department['department_id'],
            )
            slots = _future_slots_for_doctor(conn, selected_doctor['doctor_id'], days=14, max_rows=40)
            if not slots:
                return _response(False, 'No future slots are available for this doctor.')
            _persist_ctx(
                conn,
                'patient',
                user_id,
                ctx,
                {
                    'booking_flow': True,
                    'active': 'BOOK_APPOINTMENT',
                    'selected_doctor': selected_doctor,
                    'available_slots': slots,
                    'selected_slot': None,
                    'awaiting_confirmation': False,
                },
            )
            slot_rows = [[i + 1, s.get('slot_id', i + 1), selected_doctor['doctor_name'], s['date'], _format_time_for_ui(s['time']), 'Available'] for i, s in enumerate(slots)]
            slot_lines = [
                f"{i + 1}. {format_date_readable(s['date'])} - {_format_time_for_ui(s['time'])}"
                for i, s in enumerate(slots)
            ]
            return _response(
                True,
                f"Available slots for {selected_doctor['doctor_name']}:\n\n" + "\n".join(slot_lines) + "\n\nPlease select your preferred slot number.",
                'table',
                table=_table(['row', 'slot_id', 'doctor', 'date', 'time', 'status'], slot_rows),
                requires_input=True,
                next_action='BOOK_APPOINTMENT',
                missing_fields=['slot_selection'],
                quick_replies=[str(i + 1) for i in range(min(len(slots), 8))],
            )

        available_slots = ctx.get('available_slots') or _future_slots_for_doctor(conn, int(selected_doctor['doctor_id']), days=14, max_rows=40)
        chosen_slot = None
        slot_id_match = re.search(r'\bslot(?:_id)?\s*[:#]?\s*(\d+)\b', low)
        if slot_id_match:
            sid = int(slot_id_match.group(1))
            chosen_slot = next((s for s in available_slots if int(s.get('slot_id', -1)) == sid), None)
            if not chosen_slot and 1 <= sid <= len(available_slots):
                chosen_slot = available_slots[sid - 1]
        if not chosen_slot:
            idx = _extract_row_index(message)
            if idx is not None and 0 <= idx < len(available_slots):
                chosen_slot = available_slots[idx]

        if not chosen_slot:
            slot_rows = [[i + 1, s.get('slot_id', i + 1), selected_doctor['doctor_name'], s['date'], _format_time_for_ui(s['time']), 'Available'] for i, s in enumerate(available_slots)]
            return _response(
                True,
                'Invalid selection. Please choose a valid Row Number or Slot ID from the list.',
                'table',
                table=_table(['row', 'slot_id', 'doctor', 'date', 'time', 'status'], slot_rows),
                requires_input=True,
                next_action='BOOK_APPOINTMENT',
                missing_fields=['slot_selection'],
                quick_replies=[str(i + 1) for i in range(min(len(available_slots), 8))],
            )

        if not _slot_is_upcoming(chosen_slot['date'], chosen_slot['time']):
            return _response(False, 'Selected slot is in the past. Please choose a future slot.')
        if chosen_slot not in available_slots:
            return _response(False, 'Invalid slot selection for selected doctor.')
        still_available = _patient_slots(conn, int(selected_doctor['doctor_id']), chosen_slot['date'])
        if chosen_slot['time'] not in still_available:
            refreshed_slots = _future_slots_for_doctor(conn, int(selected_doctor['doctor_id']), days=14, max_rows=40)
            _persist_ctx(
                conn,
                'patient',
                user_id,
                ctx,
                {'available_slots': refreshed_slots, 'selected_slot': None, 'awaiting_confirmation': False},
            )
            return _response(
                False,
                'Selected slot is no longer available. Please pick from the refreshed slots.',
                'table',
                table=_table(['row', 'slot_id', 'doctor', 'date', 'time', 'status'], [[i + 1, s.get('slot_id', i + 1), selected_doctor['doctor_name'], s['date'], _format_time_for_ui(s['time']), 'Available'] for i, s in enumerate(refreshed_slots)]),
                requires_input=True,
                next_action='BOOK_APPOINTMENT',
                missing_fields=['slot_selection'],
                quick_replies=[str(i + 1) for i in range(min(len(refreshed_slots), 8))],
            )

        logger.info(
            'patient_booking selected slot doctor_id=%s date=%s time=%s',
            selected_doctor['doctor_id'],
            chosen_slot['date'],
            chosen_slot['time'],
        )
        _persist_ctx(
            conn,
            'patient',
            user_id,
            ctx,
            {
                'booking_flow': True,
                'active': 'BOOK_APPOINTMENT',
                'selected_doctor': selected_doctor,
                'selected_slot': chosen_slot,
                'available_slots': available_slots,
                'awaiting_confirmation': True,
            },
        )
        return _response(
            True,
            f"Confirm appointment with {selected_doctor['doctor_name']} on {format_date_readable(chosen_slot['date'])} at {_format_time_for_ui(chosen_slot['time'])}? Reply yes or no.",
            'text',
            requires_input=True,
            next_action='BOOK_APPOINTMENT',
            missing_fields=['confirmation'],
            quick_replies=['yes', 'no'],
        )

    if intent == 'VIEW_APPOINTMENTS':
        rows = conn.execute('SELECT id, doctor_name, department, appointment_date, appointment_time, status FROM appointments WHERE patient_id = ? ORDER BY appointment_date DESC, appointment_time DESC LIMIT 30', (p['id'],)).fetchall()
        if not rows:
            return _response(True, 'No appointments found.')
        return _response(
            True,
            'Appointment list.',
            'table',
            table=_table(
                ['appointment_id', 'doctor_name', 'department', 'date', 'time', 'status'],
                [[r['id'], _normalize_doctor_name(r['doctor_name']), r['department'], r['appointment_date'], _format_time_for_ui(r['appointment_time']), r['status']] for r in rows],
            ),
        )

    if intent in ['CANCEL_APPOINTMENT', 'RESCHEDULE_APPOINTMENT']:
        if intent == 'CANCEL_APPOINTMENT':
            if ctx.get('cancel_confirmation_appointment'):
                pending = ctx.get('cancel_confirmation_appointment') or {}
                low = message.lower().strip()
                if low in ('yes', 'y', 'confirm', 'ok'):
                    selected = pending
                    conn.execute(
                        'UPDATE appointments SET status = ?, ai_insight = ? WHERE id = ?',
                        ('Cancelled', 'Cancelled via patient chatbot', selected['id']),
                    )
                    _mark_slot_status(conn, selected['doctor_id'], selected['appointment_date'], selected['appointment_time'], 'Available')
                    conn.execute(
                        'INSERT INTO notifications(patient_id,doctor_id,category,title,message,is_read,created_at,notification_type,priority) VALUES(?,?,?,?,?,?,?,?,?)',
                        (p['id'], selected['doctor_id'], 'appointment', 'Appointment cancelled', f"Cancelled appointment with {selected['doctor_name']} on {selected['appointment_date']} at {selected['appointment_time']}", 0, _now(), 'appointment', 'Normal'),
                    )
                    conn.execute(
                        'INSERT INTO notifications(audience_role,doctor_id,category,title,message,is_read,created_at,notification_type,priority) VALUES(?,?,?,?,?,?,?,?,?)',
                        ('Administrator', selected['doctor_id'], 'appointment', 'Appointment cancelled', f"{p['full_name']} cancelled appointment with {selected['doctor_name']} on {selected['appointment_date']} at {selected['appointment_time']}", 0, _now(), 'appointment', 'Normal'),
                    )
                    _persist_ctx(
                        conn,
                        'patient',
                        user_id,
                        ctx,
                        {'cancel_confirmation_appointment': None, 'active': None, 'cancel_candidates': []},
                    )
                    return _response(
                        True,
                        f"Your appointment with {selected['doctor_name']} ({selected['department']}) on {selected['appointment_date']} at {selected['appointment_time']} has been cancelled successfully.",
                        'confirmation',
                        updated_dashboard=True,
                    )
                if low in ('no', 'n'):
                    _persist_ctx(
                        conn,
                        'patient',
                        user_id,
                        ctx,
                        {'cancel_confirmation_appointment': None, 'active': None},
                    )
                    return _response(True, 'Cancellation request aborted.', 'confirmation')
                return _response(True, 'Please reply Yes to confirm cancellation or No to keep appointment.', requires_input=True, missing_fields=['confirmation'])

            candidates = conn.execute(
                '''
                SELECT id, doctor_id, doctor_name, department, appointment_date, appointment_time, status
                FROM appointments
                WHERE patient_id = ?
                  AND (
                    appointment_date > ?
                    OR (appointment_date = ? AND appointment_time >= ?)
                  )
                  AND lower(status) IN ('booked','rescheduled','approved','pending')
                ORDER BY appointment_date, appointment_time
                ''',
                (p['id'], _today(), _today(), _now_hm()),
            ).fetchall()
            if not candidates:
                return _response(True, 'No cancellable upcoming appointments found.')

            text = message.lower()
            doctor_name_hint = _extract_doctor_name_for_cancel(message)
            if doctor_name_hint:
                filtered = [r for r in candidates if doctor_name_hint.lower() in str(r['doctor_name'] or '').lower()]
                if not filtered:
                    return _response(False, f'No appointment found with Dr. {doctor_name_hint.title()}')
                candidates = filtered
            selected = None
            cached_candidates = ctx.get('cancel_candidates') or []
            appt_id = _extract_appointment_id(message)
            if appt_id:
                selected = next((r for r in candidates if r['id'] == appt_id), None)
                if not selected:
                    any_appt = conn.execute(
                        'SELECT id, status, appointment_date FROM appointments WHERE id = ? AND patient_id = ?',
                        (appt_id, p['id']),
                    ).fetchone()
                    if any_appt:
                        if any_appt['appointment_date'] < _today():
                            return _response(False, 'Past appointments cannot be cancelled from chatbot.')
                        if str(any_appt['status']).lower() in ('completed', 'cancelled'):
                            return _response(False, f"Appointment already {any_appt['status']}.")
            if doctor_name_hint and len(candidates) == 1 and not appt_id:
                only = dict(candidates[0])
                _persist_ctx(
                    conn,
                    'patient',
                    user_id,
                    ctx,
                    {'active': 'CANCEL_APPOINTMENT', 'cancel_confirmation_appointment': only},
                )
                return _response(
                    True,
                    f"Confirm cancellation for appointment with {only['doctor_name']} on {only['appointment_date']} at {only['appointment_time']}? Reply Yes or No.",
                    'confirmation',
                    requires_input=True,
                    next_action='CANCEL_APPOINTMENT',
                    missing_fields=['confirmation'],
                )
            if not selected:
                idx = _ordinal_to_index(text)
                if idx is not None:
                    if 0 <= idx < len(candidates):
                        selected = candidates[idx]
                    elif 0 <= idx < len(cached_candidates):
                        cached_id = cached_candidates[idx].get('id')
                        selected = next((r for r in candidates if r['id'] == cached_id), None)
            if not selected:
                time_hint = _extract_time(message)
                date_hint = _extract_date(message)
                for r in candidates:
                    if date_hint and r['appointment_date'] != date_hint:
                        continue
                    if time_hint and r['appointment_time'] != time_hint:
                        continue
                    if r['doctor_name'].lower() in text or r['department'].lower() in text or (date_hint or time_hint):
                        selected = r
                        break

            if not selected and len(candidates) == 1:
                only = dict(candidates[0])
                _persist_ctx(
                    conn,
                    'patient',
                    user_id,
                    ctx,
                    {'active': 'CANCEL_APPOINTMENT', 'cancel_confirmation_appointment': only},
                )
                return _response(
                    True,
                    f"Confirm cancellation for appointment with {only['doctor_name']} on {only['appointment_date']} at {only['appointment_time']}? Reply Yes or No.",
                    'confirmation',
                    requires_input=True,
                    next_action='CANCEL_APPOINTMENT',
                    missing_fields=['confirmation'],
                )

            if not selected:
                _persist_ctx(
                    conn,
                    'patient',
                    user_id,
                    ctx,
                    {
                        'active': 'CANCEL_APPOINTMENT',
                        'cancel_candidates': [dict(r) for r in candidates[:10]],
                        'last_doctor_id': ctx.get('last_doctor_id'),
                        'last_department': ctx.get('last_department'),
                    },
                )
                return _response(
                    True,
                    'Please choose which appointment to cancel by appointment_id or ordinal (first/second/third).',
                    'table',
                    table=_table(
                        ['appointment_id', 'doctor_name', 'department', 'date', 'time', 'status'],
                        [[r['id'], r['doctor_name'], r['department'], r['appointment_date'], r['appointment_time'], r['status']] for r in candidates[:10]],
                    ),
                    requires_input=True,
                    next_action='CANCEL_APPOINTMENT',
                    missing_fields=['appointment_selection'],
                )

            # final guard: prevent cancel for completed/already-cancelled/past
            if not _slot_is_upcoming(selected['appointment_date'], selected['appointment_time']):
                return _response(False, 'Past appointments cannot be cancelled from chatbot.')
            if str(selected['status']).lower() in ('completed', 'cancelled'):
                return _response(False, f"Appointment already {selected['status']}.")

            conn.execute(
                'UPDATE appointments SET status = ?, ai_insight = ? WHERE id = ?',
                ('Cancelled', 'Cancelled via patient chatbot', selected['id']),
            )
            _mark_slot_status(conn, selected['doctor_id'], selected['appointment_date'], selected['appointment_time'], 'Available')
            conn.execute(
                'INSERT INTO notifications(patient_id,doctor_id,category,title,message,is_read,created_at,notification_type,priority) VALUES(?,?,?,?,?,?,?,?,?)',
                (p['id'], selected['doctor_id'], 'appointment', 'Appointment cancelled', f"Cancelled appointment with {selected['doctor_name']} on {selected['appointment_date']} at {selected['appointment_time']}", 0, _now(), 'appointment', 'Normal'),
            )
            conn.execute(
                'INSERT INTO notifications(audience_role,doctor_id,category,title,message,is_read,created_at,notification_type,priority) VALUES(?,?,?,?,?,?,?,?,?)',
                ('Administrator', selected['doctor_id'], 'appointment', 'Appointment cancelled', f"{p['full_name']} cancelled appointment with {selected['doctor_name']} on {selected['appointment_date']} at {selected['appointment_time']}", 0, _now(), 'appointment', 'Normal'),
            )
            try:
                conn.execute(
                    'INSERT INTO admin_activity_logs(admin_user_id, action_type, target_table, target_id, details, created_at) VALUES(?,?,?,?,?,?)',
                    (None, 'PATIENT_CANCEL_APPOINTMENT', 'appointments', str(selected['id']), f"Patient {p['full_name']} cancelled via chatbot", _now()),
                )
            except Exception:
                pass
            _persist_ctx(
                conn,
                'patient',
                user_id,
                ctx,
                {
                    'active': None,
                    'cancel_candidates': [],
                    'last_cancelled_appointment_id': selected['id'],
                },
            )
            return _response(
                True,
                f"Your appointment with {selected['doctor_name']} ({selected['department']}) on {selected['appointment_date']} at {selected['appointment_time']} has been cancelled successfully.",
                'confirmation',
                updated_dashboard=True,
            )

        appt_id = _extract_appointment_id(message)
        if not appt_id:
            return _response(True, 'Please provide appointment_id.', requires_input=True, missing_fields=['appointment_id'])
        appt = conn.execute('SELECT * FROM appointments WHERE id = ? AND patient_id = ?', (appt_id, p['id'])).fetchone()
        if not appt:
            return _response(False, 'Appointment not found.')
        if str(appt['status']).lower() in ('cancelled', 'completed'):
            return _response(False, f"Cannot reschedule appointment in {appt['status']} state.")
        if not _slot_is_upcoming(appt['appointment_date'], appt['appointment_time']):
            return _response(False, 'Past appointments cannot be rescheduled from chatbot.')
        date_iso = _extract_date(message)
        time_hm = _extract_time(message)
        if not date_iso or not time_hm:
            return _response(True, 'Provide new date and time: YYYY-MM-DD HH:MM', requires_input=True, missing_fields=['appointment_date', 'appointment_time'])
        slots = _patient_slots(conn, appt['doctor_id'], date_iso)
        if time_hm not in slots:
            return _response(False, 'Requested slot unavailable.', 'table', table=_table(['slot_time', 'date'], [[s, date_iso] for s in slots]))
        _mark_slot_status(conn, appt['doctor_id'], appt['appointment_date'], appt['appointment_time'], 'Available')
        conn.execute('UPDATE appointments SET appointment_date = ?, appointment_time = ?, status = ? WHERE id = ?', (date_iso, time_hm, 'Rescheduled', appt_id))
        _mark_slot_status(conn, appt['doctor_id'], date_iso, time_hm, 'Booked')
        return _response(True, f'Appointment #{appt_id} rescheduled to {date_iso} {time_hm}.', 'confirmation', updated_dashboard=True)

    if intent == 'VIEW_REPORTS':
        rows = conn.execute('SELECT id, COALESCE(report_title,title) AS title, COALESCE(report_type,department) AS type, report_date, status, file_path FROM reports WHERE patient_id = ? ORDER BY report_date DESC LIMIT 20', (p['id'],)).fetchall()
        report_rows = []
        for r in rows:
            status = str(r['status'] or '').strip()
            ready_states = {'ready', 'report ready', 'completed', 'delivered', 'available'}
            payload = _report_download_payload(r['file_path'])
            is_ready = status.lower() in ready_states and payload['status'] == 'ready'
            if is_ready:
                download_val = payload['download_url']
                status_out = 'Ready'
            else:
                download_val = payload['message'] or 'Report is not ready yet. Please check later.'
                status_out = status if status else ('Not Ready' if payload['status'] != 'missing' else 'Missing')
            test_name = r['title'] or r['type'] or 'Report'
            report_rows.append([r['id'], test_name, status_out, r['report_date'], download_val])
        return _response(
            True,
            'Report list.' if rows else 'No reports available.',
            'table' if rows else 'text',
            table=_table(['report_id', 'test_name', 'status', 'date', 'download_url'], report_rows) if rows else None,
        )

    if intent == 'VIEW_HISTORY':
        rows = conn.execute('SELECT visit_date, diagnosis, consultation_status, follow_up_date FROM consultations WHERE patient_id = ? ORDER BY visit_date DESC LIMIT 20', (p['id'],)).fetchall()
        return _response(True, 'Medical history.' if rows else 'No medical history available.', 'table' if rows else 'text', table=_table(['visit_date', 'diagnosis', 'status', 'follow_up'], [[r['visit_date'], r['diagnosis'], r['consultation_status'], r['follow_up_date'] or '-'] for r in rows]) if rows else None)

    if intent == 'VIEW_PRESCRIPTIONS':
        rows = conn.execute('SELECT medicine_name, dosage, schedule, duration_days, status FROM prescriptions WHERE patient_id = ? ORDER BY id DESC LIMIT 20', (p['id'],)).fetchall()
        return _response(True, 'Prescriptions.' if rows else 'No prescriptions found.', 'table' if rows else 'text', table=_table(['medicine', 'dosage', 'schedule', 'duration_days', 'status'], [[r['medicine_name'], r['dosage'], r['schedule'], r['duration_days'], r['status']] for r in rows]) if rows else None)

    if intent == 'VIEW_NOTIFICATIONS':
        rows = conn.execute('SELECT title, category, message, created_at, is_read FROM notifications WHERE patient_id = ? ORDER BY created_at DESC LIMIT 30', (p['id'],)).fetchall()
        return _response(True, 'Notifications.' if rows else 'No notifications found.', 'table' if rows else 'text', table=_table(['title', 'category', 'message', 'created_at', 'status'], [[r['title'], r['category'], r['message'], r['created_at'], 'Read' if r['is_read'] else 'Unread'] for r in rows]) if rows else None)

    return _response(True, 'Try: book appointment, show my appointments, cancel appointment <id>, show reports/history/prescriptions.')


def _handle_doctor(conn, user_id: int, message: str, intent: str):
    d = conn.execute('SELECT * FROM doctors WHERE user_id = ?', (user_id,)).fetchone()
    if not d:
        return _response(False, 'Doctor profile not found.')
    ctx = _load_ctx(conn, 'doctor', user_id)
    low = (message or '').lower().strip()
    if ctx.get('current_flow') == 'doctor_patient_search' and ctx.get('awaiting_patient_search_input') and intent == 'UNKNOWN':
        intent = 'SEARCH_PATIENT'
    if ctx.get('current_flow') == 'doctor_patient_details' and ctx.get('awaiting_patient_details_input') and intent in ('UNKNOWN', 'SEARCH_PATIENT'):
        intent = 'VIEW_PATIENT_DETAILS'
    if ctx.get('current_flow') == 'doctor_lab_request' and intent in ('UNKNOWN', 'SEARCH_PATIENT'):
        intent = 'REQUEST_LAB'
    if ctx.get('current_flow') == 'doctor_prescription' and intent in ('UNKNOWN', 'SEARCH_PATIENT'):
        intent = 'ADD_PRESCRIPTION'
    if ctx.get('current_flow') == 'doctor_prescription_search' and ctx.get('awaiting_prescription_search_input') and intent in ('UNKNOWN', 'SEARCH_PATIENT'):
        intent = 'VIEW_PRESCRIPTIONS'
    if ctx.get('current_flow') == 'doctor_medical_history' and intent in ('UNKNOWN', 'SEARCH_PATIENT'):
        intent = 'VIEW_PATIENT_HISTORY'
    if ctx.get('current_flow') == 'doctor_report_fetch' and intent in ('UNKNOWN', 'SEARCH_PATIENT'):
        intent = 'VIEW_REPORTS'
    report_like_query = bool(re.search(r'\b(report|reports|lab|test|result|results)\b', low))
    if ctx.get('current_flow') == 'doctor_availability' and intent == 'UNKNOWN' and not report_like_query:
        intent = 'UPDATE_AVAILABILITY'
    if intent == 'UNKNOWN' and ('show reports' in low or 'patient reports' in low):
        intent = 'VIEW_REPORTS'

    if low in ('change patient', 'select another patient', 'clear patient'):
        _persist_ctx(
            conn,
            'doctor',
            user_id,
            ctx,
            {
                'selected_patient_id': None,
                'selected_patient_name': None,
                'selected_appointment_id': None,
                'current_flow': 'doctor_patient_search',
                'awaiting_patient_search_input': True,
            },
        )
        return _response(True, 'Doctor, patient context cleared. Please enter patient name, patient ID, or appointment ID.')

    def _patient_scope_clause() -> str:
        return '''
            (
                p.assigned_doctor_id = ?
                OR EXISTS (
                    SELECT 1
                    FROM appointments a2
                    WHERE a2.patient_id = p.id
                      AND a2.doctor_id = ?
                )
                OR EXISTS (
                    SELECT 1
                    FROM lab_test_requests ltr
                    WHERE ltr.patient_id = p.id
                      AND ltr.doctor_id = ?
                )
                OR EXISTS (
                    SELECT 1
                    FROM prescriptions pr
                    WHERE pr.patient_id = p.id
                      AND pr.doctor_id = ?
                )
            )
        '''

    def _resolve_patient_rows(patient_id_token: str = '', appointment_id_token: str = '', name_token: str = '') -> List[Any]:
        if appointment_id_token:
            return conn.execute(
                '''
                SELECT
                    p.id AS patient_pk,
                    COALESCE(p.patient_id, p.id) AS patient_id,
                    COALESCE(p.full_name, p.name, a.patient_name) AS patient_name,
                    p.age,
                    p.gender,
                    COALESCE(p.phone, p.contact, '-') AS phone,
                    p.status AS patient_status,
                    p.blood_group,
                    COALESCE(p.department, a.department, '-') AS department,
                    COALESCE(p.diagnosis_summary, p.disease_condition, '-') AS diagnosis,
                    a.id AS appointment_id,
                    a.appointment_date,
                    a.appointment_time,
                    a.status
                FROM appointments a
                JOIN patients p ON p.id = a.patient_id
                WHERE a.doctor_id = ?
                  AND (CAST(a.id AS TEXT) = ? OR CAST(a.appointment_id AS TEXT) = ?)
                ORDER BY a.appointment_date DESC, a.appointment_time DESC
                LIMIT 50
                ''',
                (d['id'], appointment_id_token, appointment_id_token),
            ).fetchall()

        scope = _patient_scope_clause()
        params: List[Any] = [d['id'], d['id'], d['id'], d['id']]
        where_extra = ''
        if patient_id_token:
            where_extra = ' AND (CAST(p.id AS TEXT) = ? OR CAST(p.patient_id AS TEXT) = ?)'
            params.extend([patient_id_token, patient_id_token])
        elif name_token:
            like_value = f"%{name_token.lower().strip()}%"
            where_extra = '''
              AND (
                    lower(trim(COALESCE(p.full_name, ''))) LIKE ?
                 OR lower(trim(COALESCE(p.name, ''))) LIKE ?
                 OR EXISTS (
                    SELECT 1
                    FROM appointments ax
                    WHERE ax.patient_id = p.id
                      AND ax.doctor_id = ?
                      AND lower(trim(COALESCE(ax.patient_name, ''))) LIKE ?
                 )
              )
            '''
            params.extend([like_value, like_value, d['id'], like_value])
            logger.info('doctor_patient_search extracted_patient_name=%s logged_in_doctor_id=%s', name_token, d['id'])

        rows = conn.execute(
            f'''
            SELECT
                p.id AS patient_pk,
                COALESCE(p.patient_id, p.id) AS patient_id,
                COALESCE(p.full_name, p.name, a.patient_name) AS patient_name,
                p.age,
                p.gender,
                COALESCE(p.phone, p.contact, '-') AS phone,
                p.status AS patient_status,
                p.blood_group,
                COALESCE(p.department, '-') AS department,
                COALESCE(p.diagnosis_summary, p.disease_condition, '-') AS diagnosis,
                COALESCE(a.id, '-') AS appointment_id,
                COALESCE(a.appointment_date, '-') AS appointment_date,
                COALESCE(a.appointment_time, '-') AS appointment_time,
                COALESCE(a.status, '-') AS status
            FROM patients p
            LEFT JOIN appointments a
              ON a.patient_id = p.id
             AND a.doctor_id = ?
            WHERE {scope}
              {where_extra}
            ORDER BY p.full_name, a.appointment_date DESC, a.appointment_time DESC
            LIMIT 50
            ''',
            [d['id'], *params],
        ).fetchall()
        logger.info('doctor_patient_search matched_patient_count=%s logged_in_doctor_id=%s', len(rows), d['id'])

        if patient_id_token and not rows:
            # Numeric inputs can also be appointment IDs.
            return _resolve_patient_rows(appointment_id_token=patient_id_token)
        return rows

    def _extract_test_name(text: str) -> str:
        msg = str(text or '').strip()
        patterns = [
            r'(?:request|order)\s+(.+?)\s+for\s+patient',
            r'(?:request|order)\s+(.+?)\s+for\s+',
            r'(?:request|order)\s+(.+?)\s*$',
        ]
        for pat in patterns:
            m = re.search(pat, msg, re.IGNORECASE)
            if m:
                value = re.sub(r'\b(lab|test)\b', '', m.group(1), flags=re.IGNORECASE).strip(' .,:;')
                if value and value.lower() not in ('lab', 'test'):
                    return value.upper()
        return ''

    def _resolve_patient_for_action(text: str) -> Optional[Any]:
        lookup = _extract_doctor_patient_search_input(text)
        rows = _resolve_patient_rows(
            patient_id_token=(lookup.get('patient_id') or '').strip(),
            appointment_id_token=(lookup.get('appointment_id') or '').strip(),
            name_token=(lookup.get('patient_name') or '').strip(),
        )
        return rows[0] if rows else None

    def _selected_patient_from_ctx() -> Optional[Any]:
        selected_id = ctx.get('selected_patient_id')
        if not selected_id:
            return None
        rows = _resolve_patient_rows(patient_id_token=str(selected_id))
        if not rows:
            _persist_ctx(
                conn,
                'doctor',
                user_id,
                ctx,
                {'selected_patient_id': None, 'selected_patient_name': None, 'selected_appointment_id': None},
            )
            return None
        chosen = rows[0]
        return chosen

    def _store_selected_patient(row: Any) -> None:
        if not row:
            return
        appt_value = None
        try:
            if 'appointment_id' in row.keys():
                appt_value = row['appointment_id']
        except Exception:
            appt_value = None
        latest_ctx = _load_ctx(conn, 'doctor', user_id)
        _persist_ctx(
            conn,
            'doctor',
            user_id,
            latest_ctx,
            {
                'selected_patient_id': int(row['patient_pk']),
                'selected_patient_name': row['patient_name'],
                'selected_appointment_id': appt_value,
            },
        )

    if intent == 'GREETING':
        return _response(True, 'Sure Doctor, I am ready to help. You can ask for appointments, patients, lab status, prescriptions, or availability updates.')

    if intent == 'VIEW_TODAY_APPOINTMENTS':
        rows = conn.execute(
            '''
            SELECT a.id, a.patient_name, p.age, p.gender, a.appointment_date, a.appointment_time, a.status
            FROM appointments a
            LEFT JOIN patients p ON p.id = a.patient_id
            WHERE a.doctor_id = ? AND a.appointment_date = ?
            ORDER BY a.appointment_time
            ''',
            (d['id'], _today()),
        ).fetchall()
        if not rows:
            return _response(True, 'Doctor, you have no appointments today.')
        return _response(
            True,
            'Sure Doctor, here are your appointments for today.',
            'table',
            table=_table(
                ['Appointment ID', 'Patient Name', 'Age', 'Gender', 'Date', 'Time', 'Status'],
                [[r['id'], r['patient_name'], r['age'] or '-', r['gender'] or '-', r['appointment_date'], _format_time_for_ui(r['appointment_time']), r['status']] for r in rows],
            ),
        )

    if intent == 'VIEW_ASSIGNED_PATIENTS':
        rows = conn.execute(
            '''
            SELECT
                p.id AS patient_id,
                p.full_name,
                p.age,
                p.gender,
                COALESCE(p.phone, p.contact, '-') AS phone,
                (
                    SELECT MAX(a.appointment_date)
                    FROM appointments a
                    WHERE a.patient_id = p.id AND a.doctor_id = ?
                ) AS last_visit,
                p.status
            FROM patients p
            WHERE p.assigned_doctor_id = ?
            ORDER BY p.full_name
            LIMIT 60
            ''',
            (d['id'], d['id']),
        ).fetchall()
        if not rows:
            return _response(True, 'Doctor, no assigned patients are available right now.')
        return _response(
            True,
            'Sure Doctor, here are your assigned patients.',
            'table',
            table=_table(
                ['Patient ID', 'Patient Name', 'Age', 'Gender', 'Phone', 'Last Visit', 'Status'],
                [[r['patient_id'], r['full_name'], r['age'] or '-', r['gender'] or '-', r['phone'], r['last_visit'] or '-', r['status'] or '-'] for r in rows],
            ),
        )

    if intent == 'SEARCH_PATIENT':
        _persist_ctx(
            conn,
            'doctor',
            user_id,
            ctx,
            {'selected_patient_id': None, 'selected_patient_name': None, 'selected_appointment_id': None},
        )
        if low in ('search patient', 'find patient'):
            _persist_ctx(
                conn,
                'doctor',
                user_id,
                ctx,
                {'current_flow': 'doctor_patient_search', 'awaiting_patient_search_input': True},
            )
            return _response(True, 'Sure Doctor, please enter the patient name, patient ID, or appointment ID.', requires_input=True, missing_fields=['patient_query'])

        lookup = _extract_doctor_patient_search_input(message)
        patient_id_token = (lookup.get('patient_id') or '').strip()
        appointment_id_token = (lookup.get('appointment_id') or '').strip()
        name_token = (lookup.get('patient_name') or '').strip()
        if not patient_id_token and not appointment_id_token and not name_token:
            _persist_ctx(
                conn,
                'doctor',
                user_id,
                ctx,
                {'current_flow': 'doctor_patient_search', 'awaiting_patient_search_input': True},
            )
            return _response(True, 'Okay Doctor, please enter patient name, patient ID, or appointment ID.', requires_input=True, missing_fields=['patient_query'])

        rows = _resolve_patient_rows(patient_id_token, appointment_id_token, name_token)
        if not rows:
            _persist_ctx(
                conn,
                'doctor',
                user_id,
                ctx,
                {'current_flow': 'doctor_patient_search', 'awaiting_patient_search_input': True},
            )
            return _response(False, 'Sorry Doctor, I could not find a matching patient. Please check the name, patient ID, or appointment ID.')

        unique_rows: List[Any] = []
        seen_patient_ids = set()
        for r in rows:
            pid = int(r['patient_pk'])
            if pid not in seen_patient_ids:
                seen_patient_ids.add(pid)
                unique_rows.append(r)

        _persist_ctx(
            conn,
            'doctor',
            user_id,
            ctx,
            {'current_flow': 'doctor_patient_search', 'awaiting_patient_search_input': len(unique_rows) > 1},
        )
        msg = 'Done Doctor, here are the matching patients.'
        if len(unique_rows) > 1:
            msg = 'Sure Doctor, multiple matches found. Please choose patient_id or appointment_id.'
        else:
            chosen = unique_rows[0]
            _store_selected_patient(chosen)
            msg = f"Selected patient: {chosen['patient_name']}. What would you like to do next, Doctor?"
        return _response(
            True,
            msg,
            'table',
            table=_table(
                ['Patient ID', 'Name', 'Age', 'Gender', 'Phone', 'Appointment ID', 'Department', 'Date', 'Time', 'Status'],
                [[r['patient_id'], r['patient_name'], r['age'] or '-', r['gender'] or '-', r['phone'] or '-', r['appointment_id'], r['department'], r['appointment_date'], _format_time_for_ui(r['appointment_time']) if r['appointment_time'] not in ('-', None, '') else '-', r['status']] for r in unique_rows],
            ),
        )

    if intent == 'VIEW_PATIENT_DETAILS':
        if low in ('show patient details', 'patient details'):
            _persist_ctx(
                conn,
                'doctor',
                user_id,
                ctx,
                {'current_flow': 'doctor_patient_details', 'awaiting_patient_details_input': True},
            )
            return _response(True, 'Doctor, please enter patient name, patient ID, or appointment ID to view details.', requires_input=True, missing_fields=['patient_query'])

        lookup = _extract_doctor_patient_search_input(message)
        logger.info(
            'doctor_patient_details extracted_patient_name=%s logged_in_doctor_id=%s',
            (lookup.get('patient_name') or '').strip(),
            d['id'],
        )
        rows = _resolve_patient_rows(
            (lookup.get('patient_id') or '').strip(),
            (lookup.get('appointment_id') or '').strip(),
            (lookup.get('patient_name') or '').strip(),
        )
        if not rows:
            _persist_ctx(conn, 'doctor', user_id, ctx, {'current_flow': 'doctor_patient_details', 'awaiting_patient_details_input': True})
            return _response(False, 'Sorry Doctor, I could not find that patient.')
        logger.info('doctor_patient_details matched_patient_count=%s logged_in_doctor_id=%s', len(rows), d['id'])
        unique_rows: List[Any] = []
        seen_patient_ids = set()
        for r in rows:
            pid = int(r['patient_pk'])
            if pid not in seen_patient_ids:
                seen_patient_ids.add(pid)
                unique_rows.append(r)
        if len(unique_rows) > 1:
            detail_rows = []
            for r in unique_rows[:30]:
                last_visit = conn.execute(
                    'SELECT MAX(appointment_date) FROM appointments WHERE patient_id = ? AND doctor_id = ?',
                    (r['patient_pk'], d['id']),
                ).fetchone()[0]
                detail_rows.append([r['patient_id'], r['patient_name'], r['age'] or '-', r['gender'] or '-', r['phone'] or '-', last_visit or '-', r['patient_status'] or '-'])
            _persist_ctx(conn, 'doctor', user_id, ctx, {'current_flow': 'doctor_patient_details', 'awaiting_patient_details_input': True})
            return _response(
                True,
                'Sure Doctor, multiple patients match this name. Please choose patient ID.',
                'table',
                table=_table(['Patient ID', 'Name', 'Age', 'Gender', 'Phone', 'Last Visit', 'Status'], detail_rows),
                requires_input=True,
                missing_fields=['patient_id'],
            )
        chosen = unique_rows[0]
        last_visit = conn.execute(
            'SELECT MAX(appointment_date) FROM appointments WHERE patient_id = ? AND doctor_id = ?',
            (chosen['patient_pk'], d['id']),
        ).fetchone()[0]
        _persist_ctx(
            conn,
            'doctor',
            user_id,
            ctx,
            {
                'current_flow': None,
                'awaiting_patient_details_input': False,
                'awaiting_test_name': False,
                'awaiting_lab_input': False,
                'selected_patient_id': int(chosen['patient_pk']),
                'selected_patient_name': chosen['patient_name'],
                'selected_appointment_id': chosen['appointment_id'] if 'appointment_id' in chosen.keys() else None,
            },
        )
        return _response(
            True,
            f"Selected patient: {chosen['patient_name']}. What would you like to do next, Doctor?",
            'table',
            table=_table(
                ['Patient ID', 'Name', 'Age', 'Gender', 'Phone', 'Blood Group', 'Department', 'Diagnosis', 'Last Visit'],
                [[chosen['patient_id'], chosen['patient_name'], chosen['age'] or '-', chosen['gender'] or '-', chosen['phone'] or '-', chosen['blood_group'] or '-', chosen['department'] or '-', chosen['diagnosis'] or '-', last_visit or '-']],
            ),
        )

    if intent == 'REQUEST_LAB':
        selected_patient = _selected_patient_from_ctx()
        awaiting_test_name = bool(ctx.get('awaiting_test_name'))

        def _is_valid_test_name(value: str) -> bool:
            name = str(value or '').strip()
            if not name:
                return False
            if len(name) < 2 or len(name) > 60:
                return False
            return bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9\s\-/]{1,59}", name))

        if awaiting_test_name:
            if low in ('request lab', 'request test'):
                if selected_patient:
                    _persist_ctx(
                        conn,
                        'doctor',
                        user_id,
                        ctx,
                        {'current_flow': 'doctor_lab_request', 'awaiting_test_name': True, 'awaiting_lab_input': True, 'lab_patient_pk': selected_patient['patient_pk']},
                    )
                    return _response(True, f"Current patient: {selected_patient['patient_name']}. Doctor, which test should I request?", requires_input=True, missing_fields=['test_name'])
                return _response(True, 'Doctor, please enter patient name, patient ID, or appointment ID first.', requires_input=True, missing_fields=['patient_query'])
            patient_pk = ctx.get('lab_patient_pk') or (selected_patient['patient_pk'] if selected_patient else None)
            test_name = str(message or '').strip()
            if not _is_valid_test_name(test_name):
                return _response(True, 'Doctor, please enter a valid test name (e.g., CBC, MRI, X-Ray).', requires_input=True, missing_fields=['test_name'])
            if not patient_pk:
                _persist_ctx(
                    conn,
                    'doctor',
                    user_id,
                    ctx,
                    {'current_flow': 'doctor_lab_request', 'awaiting_test_name': True, 'lab_test_name': None},
                )
                return _response(True, 'Doctor, please enter patient name, patient ID, or appointment ID first.', requires_input=True, missing_fields=['patient_query'])

            out = create_lab_request(
                patient_id=int(patient_pk),
                test_type=test_name,
                doctor_id=d['id'],
                requested_by_role='Doctor',
                requested_by_user_id=user_id,
                priority='Urgent' if 'urgent' in low else 'Normal',
            )
            if not out.get('success'):
                return _response(False, 'Something went wrong while saving. Please try again.')
            req = conn.execute(
                '''
                SELECT id, test_id, patient_name, test_type, requested_date
                FROM lab_test_requests
                WHERE doctor_id = ? AND patient_id = ?
                ORDER BY id DESC LIMIT 1
                ''',
                (d['id'], int(patient_pk)),
            ).fetchone()
            _persist_ctx(
                conn,
                'doctor',
                user_id,
                ctx,
                {
                    'current_flow': None,
                    'awaiting_test_name': False,
                    'awaiting_lab_input': False,
                    'lab_patient_pk': patient_pk,
                    'lab_test_name': None,
                },
            )
            if selected_patient:
                _store_selected_patient(selected_patient)
            return _response(
                True,
                'Done Doctor, the lab request has been created successfully.',
                'table',
                table=_table(
                    ['Lab Request ID', 'Patient', 'Test Name', 'Status', 'Requested Date'],
                    [[req['test_id'] if req else out.get('test_id'), req['patient_name'] if req else '-', req['test_type'] if req else test_name, 'Pending', req['requested_date'] if req else _today()]],
                ),
                updated_dashboard=True,
            )

        if low in ('request lab', 'request test'):
            if selected_patient:
                _persist_ctx(
                    conn,
                    'doctor',
                    user_id,
                    ctx,
                    {
                        'current_flow': 'doctor_lab_request',
                        'awaiting_lab_input': True,
                        'awaiting_test_name': True,
                        'lab_patient_pk': selected_patient['patient_pk'],
                        'lab_test_name': None,
                    },
                )
                return _response(True, f"Current patient: {selected_patient['patient_name']}. Doctor, which test should I request?", requires_input=True, missing_fields=['test_name'])
            _persist_ctx(
                conn,
                'doctor',
                user_id,
                ctx,
                {'current_flow': 'doctor_lab_request', 'awaiting_lab_input': True, 'awaiting_test_name': False, 'lab_patient_pk': None, 'lab_test_name': None},
            )
            return _response(True, 'Okay Doctor, please enter patient name or ID, and test name. Example: request CBC for patient 976', requires_input=True, missing_fields=['patient_query', 'test_name'])

        parsed = _extract_lab_request_lookup(message)
        parsed_patient_id = (parsed.get('patient_id') or '').strip()
        parsed_appointment_id = (parsed.get('appointment_id') or '').strip()
        parsed_patient_name = (parsed.get('patient_name') or '').strip()
        has_patient_criteria = bool(parsed_patient_id or parsed_appointment_id or parsed_patient_name)
        if not has_patient_criteria and not ctx.get('lab_patient_pk') and not selected_patient:
            _persist_ctx(
                conn,
                'doctor',
                user_id,
                ctx,
                {
                    'current_flow': 'doctor_lab_request',
                    'awaiting_lab_input': True,
                    'awaiting_test_name': False,
                    'lab_test_name': (parsed.get('test_name') or '').strip() or (ctx.get('lab_test_name') or ''),
                },
            )
            return _response(True, 'Doctor, please enter patient name, patient ID, or appointment ID first.', requires_input=True, missing_fields=['patient_query'])

        patient_rows_raw: List[Any] = []
        if has_patient_criteria:
            patient_rows_raw = _resolve_patient_rows(
                patient_id_token=parsed_patient_id,
                appointment_id_token=parsed_appointment_id,
                name_token=parsed_patient_name,
            )
        patient_map: Dict[int, Any] = {}
        for pr in patient_rows_raw:
            try:
                patient_map[int(pr['patient_pk'])] = pr
            except Exception:
                pass
        patient_rows = list(patient_map.values()) if patient_map else patient_rows_raw
        patient = patient_rows[0] if len(patient_rows) == 1 else None
        if not patient and selected_patient and not has_patient_criteria:
            patient = selected_patient
        patient_pk = patient['patient_pk'] if patient else (ctx.get('lab_patient_pk') or (selected_patient['patient_pk'] if selected_patient else None))
        test_name = (parsed.get('test_name') or '').strip()
        if not test_name and not re.search(r'\brequest\s+lab\s+for\b', low, re.IGNORECASE):
            test_name = _extract_test_name(message) or ''
        test_name = test_name or (ctx.get('lab_test_name') or '')

        if len(patient_rows) > 1:
            _persist_ctx(
                conn,
                'doctor',
                user_id,
                ctx,
                {'current_flow': 'doctor_lab_request', 'awaiting_lab_input': True, 'awaiting_test_name': False, 'lab_test_name': test_name},
            )
            return _response(
                True,
                'Doctor, multiple matching patients found. Please select using patient ID or appointment ID.',
                'table',
                table=_table(
                    ['Patient ID', 'Name', 'Appointment ID', 'Department', 'Date', 'Time', 'Status'],
                    [[r['patient_id'], r['patient_name'], r['appointment_id'], r['department'], r['appointment_date'], _format_time_for_ui(r['appointment_time']) if r['appointment_time'] not in ('-', None, '') else '-', r['status']] for r in patient_rows[:20]],
                ),
                requires_input=True,
                missing_fields=['patient_query'],
            )

        if not patient and has_patient_criteria:
            return _response(False, 'Doctor, no matching patient found.')
        if not patient_pk:
            _persist_ctx(conn, 'doctor', user_id, ctx, {'current_flow': 'doctor_lab_request', 'awaiting_lab_input': True, 'awaiting_test_name': False, 'lab_test_name': test_name})
            return _response(True, 'Doctor, please enter patient name, patient ID, or appointment ID first.', requires_input=True, missing_fields=['patient_query'])
        if not test_name:
            _persist_ctx(
                conn,
                'doctor',
                user_id,
                ctx,
                {'current_flow': 'doctor_lab_request', 'awaiting_lab_input': True, 'awaiting_test_name': True, 'lab_patient_pk': patient_pk},
            )
            return _response(True, 'Doctor, which test should I request?', requires_input=True, missing_fields=['test_name'])

        out = create_lab_request(
            patient_id=int(patient_pk),
            test_type=test_name,
            doctor_id=d['id'],
            requested_by_role='Doctor',
            requested_by_user_id=user_id,
            priority='Urgent' if 'urgent' in low else 'Normal',
        )
        if not out.get('success'):
            return _response(False, 'Something went wrong while saving. Please try again.')
        req = conn.execute(
            '''
            SELECT id, test_id, patient_name, test_type, workflow_status, requested_date
            FROM lab_test_requests
            WHERE doctor_id = ? AND patient_id = ?
            ORDER BY id DESC LIMIT 1
            ''',
            (d['id'], int(patient_pk)),
        ).fetchone()
        _persist_ctx(
            conn,
            'doctor',
            user_id,
            ctx,
            {
                'current_flow': None,
                'awaiting_lab_input': False,
                'awaiting_test_name': False,
                'lab_patient_pk': patient_pk,
                'lab_test_name': None,
            },
        )
        if patient:
            _store_selected_patient(patient)
        return _response(
            True,
            'Done Doctor, the lab request has been created successfully.',
            'table',
            table=_table(
                ['Lab Request ID', 'Patient', 'Test Name', 'Status', 'Requested Date'],
                [[req['test_id'] if req else out.get('test_id'), req['patient_name'] if req else '-', req['test_type'] if req else test_name, 'Pending', req['requested_date'] if req else _today()]],
            ),
            updated_dashboard=True,
        )

    if intent == 'VIEW_LAB_STATUS':
        lookup = _extract_doctor_patient_search_input(message)
        where = 'WHERE ltr.doctor_id = ?'
        params: List[Any] = [d['id']]
        selected_patient = _selected_patient_from_ctx()
        if lookup.get('patient_id'):
            where += ' AND (CAST(ltr.patient_id AS TEXT) = ?)'
            params.append(str(lookup['patient_id']))
        elif lookup.get('patient_name'):
            where += ' AND lower(ltr.patient_name) LIKE ?'
            params.append(f"%{str(lookup['patient_name']).lower()}%")
        elif selected_patient:
            where += ' AND CAST(ltr.patient_id AS TEXT) = ?'
            params.append(str(selected_patient['patient_pk']))
        else:
            return _response(True, 'Doctor, please enter patient name, patient ID, or appointment ID first.')
        if 'pending' in low:
            where += " AND lower(ltr.workflow_status) NOT IN ('report ready','delivered','completed')"
        rows = conn.execute(
            f'''
            SELECT
                COALESCE(lr.report_number, ltr.report_id, '-') AS report_id,
                ltr.patient_name,
                ltr.test_type,
                ltr.workflow_status,
                ltr.requested_date,
                COALESCE(ltr.result_entered_at, ltr.report_ready_at, '-') AS result_date,
                COALESCE(lr.report_file_path, ltr.report_file_path, '') AS file_path
            FROM lab_test_requests ltr
            LEFT JOIN lab_reports lr
              ON lr.lab_test_request_id = ltr.id
            {where}
            ORDER BY ltr.id DESC
            LIMIT 50
            ''',
            params,
        ).fetchall()
        if not rows:
            return _response(True, 'Doctor, no lab report updates are available.')
        table_rows = []
        for r in rows:
            payload = _report_download_payload(r['file_path'])
            download = payload['download_url'] if payload['status'] == 'ready' else (payload['message'] or '-')
            table_rows.append([r['report_id'], r['patient_name'], r['test_type'], r['workflow_status'], r['requested_date'], r['result_date'], download])
        return _response(
            True,
            f"Sure Doctor, here is the lab status update. Current patient: {selected_patient['patient_name']}" if selected_patient and not lookup.get('patient_id') and not lookup.get('patient_name') else 'Sure Doctor, here is the lab status update.',
            'table',
            table=_table(['Report ID', 'Patient', 'Test Name', 'Status', 'Requested Date', 'Result Date', 'Download'], table_rows),
        )

    if intent == 'VIEW_REPORTS':
        lookup = _extract_report_patient_lookup(message)
        logger.info('doctor_report_fetch detected_intent=%s extracted_patient_name=%s', intent, lookup.get('patient_name'))
        patient_id_token = (lookup.get('patient_id') or '').strip()
        name_token = (lookup.get('patient_name') or '').strip()
        selected_patient = _selected_patient_from_ctx()
        if not patient_id_token and not name_token and selected_patient:
            patient_id_token = str(selected_patient['patient_pk'])
            name_token = ''
        if not patient_id_token and not name_token:
            _persist_ctx(
                conn,
                'doctor',
                user_id,
                ctx,
                {'current_flow': 'doctor_report_fetch'},
            )
            return _response(True, 'Doctor, please enter patient name or patient ID to view reports.', requires_input=True, missing_fields=['patient_query'])

        scoped_patients = _resolve_patient_rows(patient_id_token=patient_id_token, name_token=name_token)
        if not scoped_patients:
            _persist_ctx(
                conn,
                'doctor',
                user_id,
                ctx,
                {'current_flow': 'doctor_report_fetch'},
            )
            if name_token:
                return _response(True, f'Doctor, no reports found for {name_token}.')
            if patient_id_token:
                return _response(True, f'Doctor, no reports found for patient ID {patient_id_token}.')
            return _response(True, 'Doctor, no reports found.')

        unique_patient_ids: List[int] = []
        seen = set()
        for sp in scoped_patients:
            pid = int(sp['patient_pk'])
            if pid not in seen:
                unique_patient_ids.append(pid)
                seen.add(pid)
        placeholders = ','.join(['?'] * len(unique_patient_ids))
        ltr_cols = _table_columns(conn, 'lab_test_requests')
        lr_cols = _table_columns(conn, 'lab_reports')
        logger.info(
            'doctor_report_fetch matched_patient_count=%s logged_in_doctor_id=%s ltr_cols=%s lr_cols=%s',
            len(unique_patient_ids),
            d['id'],
            sorted(list(ltr_cols)),
            sorted(list(lr_cols)),
        )
        ltr_test_col = next((c for c in ['test_type', 'test_name', 'lab_test', 'report_type', 'type', 'test'] if c in ltr_cols), None)
        lr_test_col = next((c for c in ['test_name', 'lab_test', 'report_type', 'type', 'test', 'title'] if c in lr_cols), None)
        ltr_status_col = next((c for c in ['workflow_status', 'result_status', 'status'] if c in ltr_cols), None)
        lr_status_col = next((c for c in ['report_status', 'status'] if c in lr_cols), None)
        ltr_date_col = next((c for c in ['report_ready_at', 'result_entered_at', 'requested_date', 'created_at'] if c in ltr_cols), None)
        lr_date_col = next((c for c in ['generated_at', 'uploaded_at', 'created_at'] if c in lr_cols), None)
        ltr_file_col = 'report_file_path' if 'report_file_path' in ltr_cols else None
        lr_file_col = next((c for c in ['report_file_path', 'file_path'] if c in lr_cols), None)
        ltr_report_id_col = next((c for c in ['report_id', 'test_id', 'id'] if c in ltr_cols), 'id')
        lr_report_id_col = next((c for c in ['report_number', 'id'] if c in lr_cols), None)

        test_expr_parts = []
        if ltr_test_col:
            test_expr_parts.append(f"NULLIF(TRIM(ltr.{ltr_test_col}), '')")
        if lr_test_col:
            test_expr_parts.append(f"NULLIF(TRIM(lr.{lr_test_col}), '')")
        test_name_expr = f"COALESCE({', '.join(test_expr_parts)}, 'Medical Report')" if test_expr_parts else "'Medical Report'"

        status_expr_parts = []
        if ltr_status_col:
            status_expr_parts.append(f"NULLIF(TRIM(ltr.{ltr_status_col}), '')")
        if lr_status_col:
            status_expr_parts.append(f"NULLIF(TRIM(lr.{lr_status_col}), '')")
        status_expr = f"COALESCE({', '.join(status_expr_parts)}, 'Pending')" if status_expr_parts else "'Pending'"

        date_expr_parts = []
        if ltr_date_col:
            date_expr_parts.append(f"ltr.{ltr_date_col}")
        if lr_date_col:
            date_expr_parts.append(f"lr.{lr_date_col}")
        date_expr = f"COALESCE({', '.join(date_expr_parts)}, '-')" if date_expr_parts else "'-'"

        file_expr_parts = []
        if lr_file_col:
            file_expr_parts.append(f"lr.{lr_file_col}")
        if ltr_file_col:
            file_expr_parts.append(f"ltr.{ltr_file_col}")
        file_expr = f"COALESCE({', '.join(file_expr_parts)}, '')" if file_expr_parts else "''"

        report_id_expr_parts = []
        if lr_report_id_col:
            report_id_expr_parts.append(f"lr.{lr_report_id_col}")
        if ltr_report_id_col:
            report_id_expr_parts.append(f"ltr.{ltr_report_id_col}")
        report_id_expr = f"COALESCE({', '.join(report_id_expr_parts)}, '-')" if report_id_expr_parts else "'-'"

        report_sql = f'''
            SELECT
                {report_id_expr} AS report_id,
                COALESCE(ltr.patient_name, p.full_name, p.name, '-') AS patient_name,
                {test_name_expr} AS test_name,
                {status_expr} AS report_status,
                {date_expr} AS report_date,
                {file_expr} AS file_path,
                ltr.patient_id
            FROM lab_test_requests ltr
            LEFT JOIN lab_reports lr ON lr.lab_test_request_id = ltr.id
            LEFT JOIN patients p ON p.id = ltr.patient_id
            WHERE ltr.doctor_id = ?
              AND ltr.patient_id IN ({placeholders})
            ORDER BY ltr.id DESC
            LIMIT 80
        '''
        logger.info('doctor_report_fetch query=%s', ' '.join(report_sql.split()))
        try:
            rows = conn.execute(report_sql, [d['id'], *unique_patient_ids]).fetchall()
        except Exception:
            logger.exception('doctor_report_fetch query_failed doctor_id=%s patient_ids=%s', d['id'], unique_patient_ids)
            return _response(False, 'Sorry Doctor, I could not fetch the report right now.')
        if not rows:
            if name_token:
                return _response(True, f'Doctor, no reports found for {name_token}.')
            if patient_id_token:
                return _response(True, f'Doctor, no reports found for patient ID {patient_id_token}.')
            return _response(True, 'Doctor, no reports found.')

        display_name = name_token
        if not display_name and selected_patient:
            display_name = selected_patient['patient_name']
        table_rows = []
        for r in rows:
            payload = _report_download_payload(r['file_path'])
            download = payload['download_url'] if payload['status'] == 'ready' else (payload['message'] or '-')
            table_rows.append([r['report_id'], r['patient_name'], r['test_name'], r['report_status'], r['report_date'], download])
        if len(unique_patient_ids) == 1:
            active_patient = conn.execute(
                '''
                SELECT p.id AS patient_pk, COALESCE(p.full_name, p.name, '-') AS patient_name
                FROM patients p
                WHERE p.id = ?
                ''',
                (unique_patient_ids[0],),
            ).fetchone()
            if active_patient:
                _store_selected_patient(active_patient)
        _persist_ctx(conn, 'doctor', user_id, ctx, {'current_flow': None})
        return _response(
            True,
            f"Sure Doctor, here are the reports. Current patient: {display_name}" if display_name else 'Sure Doctor, here are the reports.',
            'table',
            table=_table(['Report ID', 'Patient', 'Test Name', 'Status', 'Date', 'Download'], table_rows),
        )

    if intent == 'UPDATE_CONSULTATION':
        selected_patient = _resolve_patient_for_action(message) or _selected_patient_from_ctx()
        if not selected_patient:
            return _response(True, 'Doctor, please enter patient name, patient ID, or appointment ID first.')
        diagnosis = ''
        notes = ''
        m_diag = re.search(r'(?:update\s+diagnosis|diagnosis)\s*[:\-]?\s*(.+)$', message, re.IGNORECASE)
        m_notes = re.search(r'(?:add\s+notes?|notes?)\s*[:\-]?\s*(.+)$', message, re.IGNORECASE)
        if m_diag:
            diagnosis = m_diag.group(1).strip()
        if m_notes:
            notes = m_notes.group(1).strip()
        if not diagnosis and not notes:
            return _response(True, 'Doctor, please provide diagnosis or notes to update.')
        existing = conn.execute(
            'SELECT id FROM consultations WHERE patient_id = ? AND doctor_id = ? ORDER BY id DESC LIMIT 1',
            (selected_patient['patient_pk'], d['id']),
        ).fetchone()
        if existing:
            conn.execute(
                '''
                UPDATE consultations
                SET diagnosis = COALESCE(NULLIF(?, ''), diagnosis),
                    doctor_notes = COALESCE(NULLIF(?, ''), doctor_notes),
                    updated_at = ?
                WHERE id = ?
                ''',
                (diagnosis, notes, _now(), existing['id']),
            )
        else:
            conn.execute(
                '''
                INSERT INTO consultations(
                    patient_id, doctor_id, visit_date, diagnosis, doctor_notes, consultation_status, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?)
                ''',
                (selected_patient['patient_pk'], d['id'], _today(), diagnosis or '-', notes or '-', 'In Progress', _now(), _now()),
            )
        _store_selected_patient(selected_patient)
        return _response(True, f"Done Doctor, notes updated for current patient: {selected_patient['patient_name']}.", updated_dashboard=True)

    if intent == 'ADD_PRESCRIPTION':
        selected_patient = _selected_patient_from_ctx()
        if low in ('write prescription', 'add prescription'):
            if selected_patient:
                _persist_ctx(conn, 'doctor', user_id, ctx, {'current_flow': 'doctor_prescription', 'awaiting_prescription_input': True, 'rx_patient_pk': selected_patient['patient_pk']})
                return _response(True, f"Current patient: {selected_patient['patient_name']}. Doctor, please enter medicine details.", requires_input=True, missing_fields=['medicine'])
            _persist_ctx(conn, 'doctor', user_id, ctx, {'current_flow': 'doctor_prescription', 'awaiting_prescription_input': True, 'rx_patient_pk': None})
            return _response(True, 'Okay Doctor, please enter patient name or ID and medicine details. Example: prescribe Paracetamol 650mg for patient 976', requires_input=True, missing_fields=['patient_query', 'medicine'])

        patient = _resolve_patient_for_action(message)
        if not patient and selected_patient:
            patient = selected_patient
        patient_pk = patient['patient_pk'] if patient else (ctx.get('rx_patient_pk') or (selected_patient['patient_pk'] if selected_patient else None))
        med_text = ''
        med_match = re.search(r'(?:prescribe|add prescription|write prescription)\s+(.+?)\s+for\s+', message, re.IGNORECASE)
        if med_match:
            med_text = med_match.group(1).strip()
        if not med_text and ' for patient' not in low and ' patient ' not in low and low not in ('write prescription', 'add prescription'):
            med_text = message.strip()

        if not patient_pk:
            _persist_ctx(conn, 'doctor', user_id, ctx, {'current_flow': 'doctor_prescription', 'awaiting_prescription_input': True})
            return _response(True, 'Doctor, please enter patient name, patient ID, or appointment ID first.', requires_input=True, missing_fields=['patient_query'])
        if not med_text:
            _persist_ctx(conn, 'doctor', user_id, ctx, {'current_flow': 'doctor_prescription', 'awaiting_prescription_input': True, 'rx_patient_pk': patient_pk})
            return _response(True, 'Doctor, please enter medicine details. Example: Paracetamol 650mg, Cetirizine 10mg.', requires_input=True, missing_fields=['medicine'])

        meds = [m.strip() for m in re.split(r',| and ', med_text, flags=re.IGNORECASE) if m.strip()]
        if not meds:
            return _response(False, 'Doctor, please enter valid medicine details.')

        inserted_rows = []
        for med in meds:
            dosage_match = re.search(r'(\d+\s*(?:mg|ml|mcg))', med, re.IGNORECASE)
            dosage = dosage_match.group(1).upper() if dosage_match else 'As advised'
            medicine_name = re.sub(r'\d+\s*(?:mg|ml|mcg)', '', med, flags=re.IGNORECASE).strip(' -')
            if not medicine_name:
                medicine_name = med
            conn.execute(
                '''
                INSERT INTO prescriptions(
                    patient_id, doctor_id, medicine_name, dosage, schedule, duration_days, instructions,
                    refill_required, status, start_date, end_date, created_at, frequency, timing, remarks, prescribed_date
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ''',
                (
                    int(patient_pk),
                    d['id'],
                    medicine_name,
                    dosage,
                    'After food',
                    5,
                    'As directed by doctor',
                    0,
                    'Active',
                    _today(),
                    (datetime.now().date() + timedelta(days=5)).isoformat(),
                    _now(),
                    'BD',
                    'After food',
                    'Saved via doctor chatbot',
                    _today(),
                ),
            )
            inserted_rows.append([medicine_name, dosage, 'BD', '5 days', 'After food', 'As directed by doctor'])

        _persist_ctx(conn, 'doctor', user_id, ctx, {'current_flow': None, 'awaiting_prescription_input': False, 'rx_patient_pk': None})
        if patient:
            _store_selected_patient(patient)
        return _response(
            True,
            f"Prescription saved successfully, Doctor. Current patient: {patient['patient_name'] if patient else ctx.get('selected_patient_name')}",
            'table',
            table=_table(['Medicine', 'Dosage', 'Frequency', 'Duration', 'Before/After Food', 'Instructions'], inserted_rows),
            updated_dashboard=True,
        )

    if intent == 'VIEW_PRESCRIPTIONS':
        selected_patient = _selected_patient_from_ctx()
        if low in ('show prescription', 'view prescription', 'show prescriptions', 'view prescriptions', 'show medicines', 'view medicines'):
            if selected_patient:
                lookup = {'patient_id': str(selected_patient['patient_pk']), 'patient_name': selected_patient['patient_name']}
                patient_id_token = lookup['patient_id']
                name_token = ''
            else:
                _persist_ctx(
                    conn,
                    'doctor',
                    user_id,
                    ctx,
                    {'current_flow': 'doctor_prescription_search', 'awaiting_prescription_search_input': True},
                )
                return _response(True, 'Doctor, please enter patient name or patient ID.', requires_input=True, missing_fields=['patient_query'])
        else:
            lookup = _extract_prescription_patient_lookup(message)
            patient_id_token = (lookup.get('patient_id') or '').strip()
            name_token = (lookup.get('patient_name') or '').strip()
            if not patient_id_token and not name_token and selected_patient:
                patient_id_token = str(selected_patient['patient_pk'])

        if not patient_id_token and not name_token:
            _persist_ctx(
                conn,
                'doctor',
                user_id,
                ctx,
                {'current_flow': 'doctor_prescription_search', 'awaiting_prescription_search_input': True},
            )
            return _response(True, 'Doctor, please enter patient name, patient ID, or appointment ID first.', requires_input=True, missing_fields=['patient_query'])

        scoped_patients = _resolve_patient_rows(patient_id_token=patient_id_token, name_token=name_token)
        if not scoped_patients:
            _persist_ctx(
                conn,
                'doctor',
                user_id,
                ctx,
                {'current_flow': 'doctor_prescription_search', 'awaiting_prescription_search_input': True},
            )
            return _response(False, 'Doctor, no matching patient found.')

        unique_patient_ids = []
        seen = set()
        for sp in scoped_patients:
            pid = int(sp['patient_pk'])
            if pid not in seen:
                unique_patient_ids.append(pid)
                seen.add(pid)
        placeholders = ','.join(['?'] * len(unique_patient_ids))
        rows = conn.execute(
            f'''
            SELECT pr.id AS prescription_id, p.full_name AS patient_name, pr.medicine_name, pr.dosage,
                   COALESCE(pr.frequency, '-') AS frequency, COALESCE(pr.duration_days, '-') AS duration_days,
                   COALESCE(pr.prescribed_date, substr(pr.created_at,1,10), '-') AS prescribed_date
            FROM prescriptions pr
            JOIN patients p ON p.id = pr.patient_id
            WHERE pr.doctor_id = ?
              AND pr.patient_id IN ({placeholders})
            ORDER BY pr.id DESC
            LIMIT 80
            ''',
            [d['id'], *unique_patient_ids],
        ).fetchall()
        if not rows:
            target_label = name_token or (f'patient ID {patient_id_token}' if patient_id_token else 'selected patient')
            _persist_ctx(
                conn,
                'doctor',
                user_id,
                ctx,
                {'current_flow': 'doctor_prescription_search', 'awaiting_prescription_search_input': False},
            )
            return _response(True, f'Doctor, no prescriptions found for {target_label}.')
        active_patient = selected_patient
        if not active_patient and len(unique_patient_ids) == 1:
            active_patient = conn.execute(
                '''
                SELECT p.id AS patient_pk, COALESCE(p.full_name, p.name, '-') AS patient_name, '-' AS appointment_id
                FROM patients p
                WHERE p.id = ?
                ''',
                (unique_patient_ids[0],),
            ).fetchone()
        _persist_ctx(
            conn,
            'doctor',
            user_id,
            ctx,
            {'current_flow': None, 'awaiting_prescription_search_input': False},
        )
        if active_patient:
            _store_selected_patient(active_patient)
        return _response(
            True,
            f"Sure Doctor, here are the prescriptions. Current patient: {active_patient['patient_name']}" if active_patient else 'Sure Doctor, here are the prescriptions.',
            'table',
            table=_table(
                ['Prescription ID', 'Patient', 'Medicine', 'Dosage', 'Frequency', 'Duration', 'Date'],
                [[r['prescription_id'], r['patient_name'], r['medicine_name'], r['dosage'], r['frequency'], r['duration_days'], r['prescribed_date']] for r in rows],
            ),
        )

    if intent == 'VIEW_PATIENT_HISTORY':
        if low in ('show medical history', 'medical history', 'patient history'):
            selected_patient = _selected_patient_from_ctx()
            if selected_patient:
                patient = selected_patient
            else:
                _persist_ctx(conn, 'doctor', user_id, ctx, {'current_flow': 'doctor_medical_history', 'awaiting_history_input': True})
                return _response(True, 'Okay Doctor, please enter patient name, patient ID, or appointment ID for history.', requires_input=True, missing_fields=['patient_query'])
        else:
            patient = _resolve_patient_for_action(message) or _selected_patient_from_ctx()
        if not patient:
            _persist_ctx(conn, 'doctor', user_id, ctx, {'current_flow': 'doctor_medical_history', 'awaiting_history_input': True})
            return _response(False, 'Sorry Doctor, I could not find that patient.')
        rows = conn.execute(
            '''
            SELECT
                COALESCE(c.visit_date, a.appointment_date) AS visit_date,
                p.full_name AS patient_name,
                COALESCE(c.diagnosis, c.provisional_diagnosis, p.diagnosis_summary, '-') AS diagnosis,
                COALESCE(c.symptoms, p.symptoms, '-') AS symptoms,
                COALESCE(c.treatment_plan, '-') AS treatment,
                COALESCE(c.doctor_notes, a.notes, '-') AS notes
            FROM patients p
            LEFT JOIN consultations c ON c.patient_id = p.id AND c.doctor_id = ?
            LEFT JOIN appointments a ON a.patient_id = p.id AND a.doctor_id = ?
            WHERE p.id = ?
            ORDER BY visit_date DESC
            LIMIT 40
            ''',
            (d['id'], d['id'], patient['patient_pk']),
        ).fetchall()
        if not rows:
            return _response(True, 'Doctor, no medical history records are available for this patient.')
        _persist_ctx(conn, 'doctor', user_id, ctx, {'current_flow': None, 'awaiting_history_input': False})
        _store_selected_patient(patient)
        return _response(
            True,
            f"Sure Doctor, here is the medical history. Current patient: {patient['patient_name']}",
            'table',
            table=_table(
                ['Date', 'Patient', 'Diagnosis', 'Symptoms', 'Treatment', 'Notes', 'Doctor'],
                [[r['visit_date'], r['patient_name'], r['diagnosis'], r['symptoms'], r['treatment'], r['notes'], d['full_name']] for r in rows],
            ),
        )

    if intent == 'UPDATE_AVAILABILITY':
        block_action = 'block' in low
        open_action = 'open slot' in low or low.startswith('open ')
        date_iso = _extract_date(message) or _today()
        time_hm = _extract_time(message)
        if block_action or open_action:
            if not time_hm:
                _persist_ctx(conn, 'doctor', user_id, ctx, {'current_flow': 'doctor_availability'})
                return _response(True, 'Doctor, please provide slot time in HH:MM format.', requires_input=True, missing_fields=['slot_time'])
            _mark_slot_status(conn, d['id'], date_iso, time_hm, 'Available' if open_action else 'Booked')
            return _response(
                True,
                'Done Doctor, your availability has been updated.',
                'table',
                table=_table(['Date', 'Start Time', 'End Time', 'Status'], [[date_iso, _format_time_for_ui(time_hm), _format_time_for_ui(time_hm), 'Open' if open_action else 'Blocked']]),
                updated_dashboard=True,
            )
        start, end = parse_shift_from_text(message)
        if not start or not end:
            _persist_ctx(conn, 'doctor', user_id, ctx, {'current_flow': 'doctor_availability'})
            return _response(True, 'Doctor, please provide shift like 09:00 to 17:00.', requires_input=True, missing_fields=['shift_start', 'shift_end'])
        res = update_doctor_shift(d['id'], shift_start=start, shift_end=end, admin_user_id=user_id)
        if not res.get('success'):
            return _response(False, 'Something went wrong while saving. Please try again.')
        _persist_ctx(conn, 'doctor', user_id, ctx, {'current_flow': None})
        return _response(
            True,
            'Done Doctor, your availability has been updated.',
            'table',
            table=_table(['Date', 'Start Time', 'End Time', 'Status'], [[_today(), _format_time_for_ui(start), _format_time_for_ui(end), 'Available']]),
            updated_dashboard=True,
        )

    if intent == 'VIEW_EMERGENCY_CASES':
        rows = conn.execute(
            '''
            SELECT p.full_name AS patient_name, e.case_type, e.severity, e.arrival_time, e.status
            FROM emergency_cases e
            LEFT JOIN patients p ON p.id = e.patient_id
            WHERE e.doctor_id = ?
            ORDER BY e.arrival_time DESC
            LIMIT 40
            ''',
            (d['id'],),
        ).fetchall()
        if not rows:
            return _response(True, 'Doctor, there are no active emergency cases right now.')
        return _response(
            True,
            'Sure Doctor, here are the emergency cases.',
            'table',
            table=_table(['Patient', 'Issue', 'Priority', 'Time', 'Status'], [[r['patient_name'] or '-', r['case_type'] or '-', r['severity'] or '-', r['arrival_time'] or '-', r['status'] or '-'] for r in rows]),
        )

    if intent == 'VIEW_NOTIFICATIONS' or low == 'any updates':
        rows = conn.execute(
            '''
            SELECT created_at, title, message, is_read
            FROM notifications
            WHERE doctor_id = ? OR user_id = ? OR audience_role = 'Doctor'
            ORDER BY created_at DESC
            LIMIT 40
            ''',
            (d['id'], user_id),
        ).fetchall()
        if not rows:
            return _response(True, 'Doctor, there are no new notifications.')
        return _response(
            True,
            'Sure Doctor, here are your notifications.',
            'table',
            table=_table(['Date', 'Title', 'Message', 'Status'], [[r['created_at'], r['title'], r['message'], 'Read' if r['is_read'] else 'Unread'] for r in rows]),
        )

    return _response(
        True,
        'Sure Doctor, try one of these: show today appointments, show assigned patients, search patient, show patient details, request lab, show lab status, write prescription, show prescription, show medical history, update availability, show emergency cases, show my notifications.',
    )

def _handle_admin(conn, user_id: int, message: str, intent: str):
    low = message.lower()
    ctx = _load_ctx(conn, 'admin', user_id)

    def _yes_text(s: str) -> bool:
        t = (s or '').strip().lower()
        return t in {'yes', 'y', 'ok', 'okay', 'confirm', 'proceed', 'do it', 'place order'}

    def _no_text(s: str) -> bool:
        t = (s or '').strip().lower()
        return t in {'no', 'n', 'cancel', 'stop', 'not now'}

    def _log_admin_audit(action_type: str, target_table: Optional[str] = None, target_id: Optional[Any] = None, details: Optional[str] = None) -> None:
        try:
            conn.execute(
                '''
                INSERT INTO admin_activity_logs(admin_user_id, action_type, target_table, target_id, details, created_at)
                VALUES(?,?,?,?,?,?)
                ''',
                (user_id, action_type, target_table, str(target_id) if target_id is not None else None, details, _now()),
            )
            log_audit_event(
                user_id=user_id,
                role='Admin',
                action=action_type,
                module=target_table or 'admin',
                description=details or '',
                conn=conn,
            )
        except Exception:
            logger.exception('admin audit logging failed action=%s user_id=%s', action_type, user_id)

    def _normalize_user_role(raw_role: str) -> str:
        role_map = {
            'patient': 'Patient',
            'doctor': 'Doctor',
            'administrator': 'Administrator',
            'admin': 'Administrator',
            'lab': 'Lab',
        }
        return role_map.get((raw_role or '').strip().lower(), '')

    def _extract_add_user_details(raw_text: str) -> Dict[str, Any]:
        raw = re.sub(r'\s+', ' ', (raw_text or '').strip())
        out: Dict[str, Any] = {}

        role_m = re.search(r'\b(?:role\s*[:=]?\s*|as\s+)(patient|doctor|administrator|admin|lab)\b', raw, re.IGNORECASE)
        if not role_m:
            role_m = re.search(r'\b(patient|doctor|administrator|admin|lab)\b', raw, re.IGNORECASE)
        if role_m:
            out['role'] = _normalize_user_role(role_m.group(1))

        email_m = re.search(r'\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b', raw)
        if email_m:
            out['email'] = email_m.group(1).strip()

        phone_m = re.search(r'\b(\+?\d[\d\s\-]{7,}\d)\b', raw)
        if phone_m:
            out['phone'] = re.sub(r'\s+', ' ', phone_m.group(1)).strip()

        username_m = re.search(r'\busername\s*[:=]?\s*([A-Za-z0-9_.-]{3,})\b', raw, re.IGNORECASE)
        if username_m:
            out['username'] = username_m.group(1).strip()

        password_m = re.search(r'\b(?:password|pass)\s*[:=]?\s*([^\s,;]+)\b', raw, re.IGNORECASE)
        if password_m:
            out['password'] = password_m.group(1).strip()

        name_m = re.search(
            r'\b(?:full\s*name|name)\s*[:=]?\s*([A-Za-z][A-Za-z\s.\'-]{1,80}?)(?=\s+\b(?:role|as|email|phone|contact|username|password|pass)\b|$|,|;)',
            raw,
            re.IGNORECASE,
        )
        if name_m:
            out['full_name'] = re.sub(r'\s+', ' ', name_m.group(1)).strip(' ,.-')
        else:
            lead = re.search(r'^\s*(?:add|create|register)(?:\s+new)?(?:\s+account|\s+user)\s+(.+)$', raw, re.IGNORECASE)
            body = lead.group(1).strip() if lead else raw
            body = re.sub(
                r'\b(?:role|as|email|phone|contact|username|password|pass)\b.*$',
                '',
                body,
                flags=re.IGNORECASE,
            ).strip(' ,.-')
            if body and not re.search(r'@|\d{5,}', body):
                out['full_name'] = body

        return out

    def _extract_order_item_entities(raw_text: str) -> Dict[str, Any]:
        cleaned = re.sub(r'\s+', ' ', (raw_text or '').strip())
        quantity = 10
        qty_match = re.search(r'\b(\d+)\s*(?:units?|qty|quantity)\b', cleaned, re.IGNORECASE)
        if qty_match:
            quantity = max(1, int(qty_match.group(1)))
        else:
            lead_qty = re.search(r'^\s*order\s+(\d+)\b', cleaned, re.IGNORECASE)
            if lead_qty:
                quantity = max(1, int(lead_qty.group(1)))

        supplier_name = None
        supplier_match = re.search(r'\bfrom\s+(.+)$', cleaned, re.IGNORECASE)
        if supplier_match:
            supplier_name = supplier_match.group(1).strip(' .,-')

        item_part = cleaned
        item_part = re.sub(r'^\s*(?:please\s+)?(?:place\s+)?order(?:\s+item)?(?:\s+for)?\s*', '', item_part, flags=re.IGNORECASE)
        item_part = re.sub(r'^\s*\d+\s*(?:units?|qty|quantity)?\s*(?:of)?\s*', '', item_part, flags=re.IGNORECASE)
        item_part = re.sub(r'\bfrom\s+.+$', '', item_part, flags=re.IGNORECASE).strip(' .,-')

        return {
            'quantity': quantity,
            'item_name': item_part or None,
            'supplier_name': supplier_name,
        }

    def _resolve_supplier(candidate: str):
        if not candidate:
            return None
        row = conn.execute(
            'SELECT id, supplier_name FROM suppliers WHERE lower(trim(supplier_name)) = lower(trim(?)) LIMIT 1',
            (candidate,),
        ).fetchone()
        if row:
            return row
        return conn.execute(
            'SELECT id, supplier_name FROM suppliers WHERE lower(supplier_name) LIKE ? ORDER BY supplier_name LIMIT 1',
            (f"%{candidate.lower()}%",),
        ).fetchone()

    def _create_single_item_order(item_row: Any, quantity: int, supplier_row: Any) -> Dict[str, Any]:
        qty = max(1, int(quantity or 10))
        conn.execute(
            '''
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_name TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                supplier TEXT,
                status TEXT NOT NULL DEFAULT 'Order Placed',
                inventory_item_id INTEGER,
                supplier_id INTEGER,
                created_by_user_id INTEGER,
                created_at TEXT NOT NULL
            )
            '''
        )
        conn.execute(
            '''
            INSERT INTO orders(item_name, quantity, supplier, status, inventory_item_id, supplier_id, created_by_user_id, created_at)
            VALUES(?,?,?,?,?,?,?,?)
            ''',
            (
                item_row['item_name'],
                qty,
                supplier_row['supplier_name'],
                'Order Placed',
                int(item_row['id']),
                int(supplier_row['id']),
                int(user_id),
                _now(),
            ),
        )
        reorder_level = int(item_row['reorder_level'] or 10)
        stock_level = int(item_row['stock_level'] or 0)
        conn.execute(
            '''
            INSERT INTO reorder_requests(
                inventory_item_id, supplier_id, current_quantity, suggested_quantity, threshold_quantity,
                status, source, requested_by_user_id, note, created_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?)
            ''',
            (
                int(item_row['id']),
                int(supplier_row['id']),
                stock_level,
                qty,
                reorder_level,
                'Requested',
                'chatbot',
                int(user_id),
                f'Single-item order placed via admin chatbot for {item_row["item_name"]}',
                _now(),
            ),
        )
        _log_admin_audit('ORDER_ITEM', 'orders', item_row['id'], f'item={item_row["item_name"]}, qty={qty}, supplier={supplier_row["supplier_name"]}')
        return _response(
            True,
            'Order placed successfully.',
            'table',
            table=_table(['item_name', 'quantity', 'supplier', 'status'], [[item_row['item_name'], qty, supplier_row['supplier_name'], 'Order Placed']]),
            updated_dashboard=True,
        )

    if (ctx.get('state') == 'WAITING_FOR_ADD_USER_DETAILS' and intent in {'UNKNOWN', 'ADD_USER'}) or intent == 'ADD_USER':
        if ctx.get('state') == 'WAITING_FOR_ADD_USER_DETAILS' and _no_text(message):
            _persist_ctx(conn, 'admin', user_id, ctx, {'state': None, 'pending_add_user': {}})
            return _response(True, 'User creation cancelled.')

        parsed = _extract_add_user_details(message)
        if parsed.get('password'):
            if len(parsed['password'])<8:
                return _response(False,'Use at least eight characters for the password.')
            parsed['credential_hash']=generate_password_hash(parsed.pop('password'))
        is_explicit_add_user = (intent == 'ADD_USER')
        is_bare_add_user = bool(re.fullmatch(r'\s*(add user|create user|register user|add new user|create new account)\s*', message or '', re.IGNORECASE))
        pending = {}
        if not is_explicit_add_user:
            pending = ctx.get('pending_add_user') if isinstance(ctx.get('pending_add_user'), dict) else {}
        merged = dict(pending)
        merged.update({k: v for k, v in parsed.items() if v})

        if is_explicit_add_user and is_bare_add_user:
            merged = {}

        required_missing: List[str] = []
        if not merged.get('full_name'):
            required_missing.append('full_name')
        if not merged.get('role'):
            required_missing.append('role')
        if not merged.get('username'):
            required_missing.append('username')
        if not merged.get('credential_hash'):
            required_missing.append('password')
        if not (merged.get('email') or merged.get('phone')):
            required_missing.append('email_or_phone')

        if required_missing:
            _persist_ctx(
                conn,
                'admin',
                user_id,
                ctx,
                {'state': 'WAITING_FOR_ADD_USER_DETAILS', 'pending_add_user': merged},
            )
            return _response(
                True,
                'Please provide name, role, email/phone, username, and password.',
                requires_input=True,
                missing_fields=required_missing,
            )

        role_value = _normalize_user_role(str(merged.get('role')))
        if not role_value:
            _persist_ctx(conn, 'admin', user_id, ctx, {'state': 'WAITING_FOR_ADD_USER_DETAILS', 'pending_add_user': merged})
            return _response(True, 'Please provide a valid role: Patient, Doctor, Administrator, or Lab.', requires_input=True, missing_fields=['role'])

        username = str(merged.get('username')).strip()
        password = merged['credential_hash']
        full_name = str(merged.get('full_name')).strip()
        email = str(merged.get('email') or '').strip()
        phone = str(merged.get('phone') or '').strip()
        if not email:
            email = f"{re.sub(r'[^a-z0-9._-]', '', username.lower())}@hospital.local"
        contact = phone or email

        dup = conn.execute(
            'SELECT id FROM users WHERE lower(username) = ? OR lower(email) = ? LIMIT 1',
            (username.lower(), email.lower()),
        ).fetchone()
        if dup:
            _persist_ctx(conn, 'admin', user_id, ctx, {'state': 'WAITING_FOR_ADD_USER_DETAILS', 'pending_add_user': merged})
            return _response(False, 'Duplicate user: username/email already exists.')

        cur = conn.execute(
            '''
            INSERT INTO users(username, password, email, role, full_name, contact, is_active, last_active)
            VALUES(?,?,?,?,?,?,1,?)
            ''',
            (username, password, email, role_value, full_name, contact, _now()),
        )
        new_user_id = cur.lastrowid
        _log_admin_audit('USER_CREATED', 'users', int(new_user_id), f'role={role_value}, username={username}')
        _persist_ctx(conn, 'admin', user_id, ctx, {'state': None, 'pending_add_user': {}})
        return _response(
            True,
            'User created successfully.',
            'table',
            table=_table(['full_name', 'role', 'username', 'status'], [[full_name, role_value, username, 'Created']]),
            updated_dashboard=True,
        )

    if (ctx.get('state') in {'WAITING_FOR_SUPPLIER_SELECTION', 'WAITING_FOR_ORDER_ITEM_SUPPLIER'} and intent == 'UNKNOWN') or intent == 'SELECT_SUPPLIER':
        candidate = ''
        sm = re.search(r'(?:select|choose|pick)\s+supplier\s+(.+)$', message, re.IGNORECASE)
        if sm:
            candidate = sm.group(1).strip(' .,-')
        elif ctx.get('state') in {'WAITING_FOR_SUPPLIER_SELECTION', 'WAITING_FOR_ORDER_ITEM_SUPPLIER'}:
            candidate = (message or '').strip(' .,-')
        if not candidate:
            return _response(True, 'Please provide supplier name. Example: select supplier BioTrack Diagnostics', requires_input=True, missing_fields=['supplier_name'])
        row = _resolve_supplier(candidate)
        if not row:
            return _response(False, f'Supplier "{candidate}" was not found.')
        if ctx.get('state') == 'WAITING_FOR_ORDER_ITEM_SUPPLIER':
            item_id = ctx.get('pending_order_item_id')
            quantity = int(ctx.get('pending_order_quantity') or 10)
            if not item_id:
                _persist_ctx(conn, 'admin', user_id, ctx, {'state': None})
                return _response(False, 'Order item context expired. Please place the order again.')
            item_row = conn.execute(
                '''
                SELECT
                    id,
                    item_name,
                    CAST(COALESCE(quantity, 0) AS INTEGER) AS stock_level,
                    CAST(COALESCE(NULLIF(reorder_level, 0), NULLIF(min_stock_level, 0), 10) AS INTEGER) AS reorder_level
                FROM inventory_items
                WHERE id = ?
                ''',
                (int(item_id),),
            ).fetchone()
            if not item_row:
                _persist_ctx(conn, 'admin', user_id, ctx, {'state': None})
                return _response(False, 'Requested inventory item was not found.')
            _persist_ctx(
                conn,
                'admin',
                user_id,
                ctx,
                {
                    'state': None,
                    'pending_order_item_id': None,
                    'pending_order_item_name': None,
                    'pending_order_quantity': None,
                    'selected_supplier_id': None,
                    'selected_supplier_name': None,
                    'supplier_candidates': [],
                },
            )
            return _create_single_item_order(item_row, quantity, row)
        _persist_ctx(
            conn,
            'admin',
            user_id,
            ctx,
            {
                'state': 'ORDER_CONFIRMATION',
                'selected_supplier_id': int(row['id']),
                'selected_supplier_name': row['supplier_name'],
            },
        )
        return _response(
            True,
            f'Supplier selected: {row["supplier_name"]}. Do you want to place order for all low stock items?',
            'table',
            table=_table(['supplier'], [[row['supplier_name']]]),
            requires_input=True,
            missing_fields=['order_confirmation'],
        )

    if intent == 'ORDER_ITEM':
        parsed = _extract_order_item_entities(message)
        item_name = (parsed.get('item_name') or '').strip()
        quantity = int(parsed.get('quantity') or 10)
        supplier_name = (parsed.get('supplier_name') or '').strip()

        if not item_name:
            return _response(
                True,
                'Please provide item name. Example: order 20 units of Fetal Doppler Gel from BioTrack Diagnostics',
                requires_input=True,
                missing_fields=['item_name'],
            )

        item_row = conn.execute(
            '''
            SELECT
                id,
                item_name,
                CAST(COALESCE(quantity, 0) AS INTEGER) AS stock_level,
                CAST(COALESCE(NULLIF(reorder_level, 0), NULLIF(min_stock_level, 0), 10) AS INTEGER) AS reorder_level
            FROM inventory_items
            WHERE lower(trim(item_name)) = lower(trim(?))
            LIMIT 1
            ''',
            (item_name,),
        ).fetchone()
        if not item_row:
            item_row = conn.execute(
                '''
                SELECT
                    id,
                    item_name,
                    CAST(COALESCE(quantity, 0) AS INTEGER) AS stock_level,
                    CAST(COALESCE(NULLIF(reorder_level, 0), NULLIF(min_stock_level, 0), 10) AS INTEGER) AS reorder_level
                FROM inventory_items
                WHERE lower(item_name) LIKE ?
                ORDER BY item_name
                LIMIT 1
                ''',
                (f"%{item_name.lower()}%",),
            ).fetchone()
        if not item_row:
            return _response(False, f'Inventory item "{item_name}" was not found.')

        if supplier_name:
            supplier_row = _resolve_supplier(supplier_name)
            if not supplier_row:
                return _response(False, f'Supplier "{supplier_name}" was not found.')
            return _create_single_item_order(item_row, quantity, supplier_row)

        suppliers = conn.execute(
            'SELECT supplier_name, contact_person, phone, email, city FROM suppliers ORDER BY supplier_name'
        ).fetchall()
        _persist_ctx(
            conn,
            'admin',
            user_id,
            ctx,
            {
                'state': 'WAITING_FOR_ORDER_ITEM_SUPPLIER',
                'pending_order_item_id': int(item_row['id']),
                'pending_order_item_name': item_row['item_name'],
                'pending_order_quantity': quantity,
                'supplier_candidates': [r['supplier_name'] for r in suppliers],
            },
        )
        return _response(
            True,
            f'Please select supplier for {item_row["item_name"]} ({quantity} units). Use: select supplier <name>',
            'table' if suppliers else 'text',
            table=_table(
                ['supplier_name', 'contact_person', 'phone', 'email', 'city'],
                [[r['supplier_name'], r['contact_person'], r['phone'], r['email'], r['city']] for r in suppliers],
            ) if suppliers else None,
            requires_input=True,
            missing_fields=['supplier_name'],
        )

    if ctx.get('state') == 'ORDER_CONFIRMATION' and intent == 'UNKNOWN':
        if _yes_text(message):
            intent = 'PLACE_ORDER'
        elif _no_text(message):
            _persist_ctx(
                conn,
                'admin',
                user_id,
                ctx,
                {'state': None, 'selected_supplier_id': None, 'selected_supplier_name': None},
            )
            return _response(True, 'Order flow cancelled.')

    if intent == 'PLACE_ORDER':
        supplier_id = ctx.get('selected_supplier_id')
        supplier_name = ctx.get('selected_supplier_name')
        if not supplier_id or not supplier_name:
            return _response(True, 'Please select a supplier first. Example: select supplier BioTrack Diagnostics', requires_input=True, missing_fields=['supplier_name'])

        low_items = conn.execute(
            '''
            SELECT
                id,
                item_name,
                CAST(COALESCE(quantity, 0) AS INTEGER) AS stock_level,
                CAST(COALESCE(NULLIF(reorder_level, 0), NULLIF(min_stock_level, 0), 10) AS INTEGER) AS reorder_level
            FROM inventory_items
            WHERE CAST(COALESCE(quantity, 0) AS INTEGER) <= CAST(COALESCE(NULLIF(reorder_level, 0), NULLIF(min_stock_level, 0), 10) AS INTEGER) + 5
            ORDER BY item_name
            LIMIT 200
            ''',
        ).fetchall()
        if not low_items:
            _persist_ctx(
                conn,
                'admin',
                user_id,
                ctx,
                {'state': None, 'selected_supplier_id': None, 'selected_supplier_name': None},
            )
            return _response(True, 'No low stock items found to place order.')

        out_rows: List[List[Any]] = []
        for item in low_items:
            current_qty = int(item['stock_level'] or 0)
            threshold = int(item['reorder_level'] or 10)
            suggested_qty = max((threshold + 10) - current_qty, 5)
            existing = conn.execute(
                '''
                SELECT id
                FROM reorder_requests
                WHERE inventory_item_id = ? AND supplier_id = ?
                  AND lower(COALESCE(status, '')) IN ('requested', 'pending', 'open')
                ORDER BY id DESC
                LIMIT 1
                ''',
                (item['id'], int(supplier_id)),
            ).fetchone()
            if existing:
                order_status = 'Already Requested'
            else:
                conn.execute(
                    '''
                    INSERT INTO reorder_requests(
                        inventory_item_id, supplier_id, current_quantity, suggested_quantity, threshold_quantity,
                        status, source, requested_by_user_id, note, created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?)
                    ''',
                    (
                        int(item['id']),
                        int(supplier_id),
                        current_qty,
                        int(suggested_qty),
                        threshold,
                        'Requested',
                        'chatbot',
                        int(user_id),
                        f'Placed via admin chatbot for supplier {supplier_name}',
                        _now(),
                    ),
                )
                order_status = 'Requested'
            out_rows.append([item['item_name'], suggested_qty, supplier_name, order_status])

        _persist_ctx(
            conn,
            'admin',
            user_id,
            ctx,
            {'state': None, 'selected_supplier_id': None, 'selected_supplier_name': None, 'supplier_candidates': []},
        )
        _log_admin_audit('PLACE_ORDER', 'reorder_requests', None, f'supplier={supplier_name}, items={len(out_rows)}')
        return _response(
            True,
            'Order request created for low stock items.',
            'table',
            table=_table(['item_name', 'quantity', 'supplier', 'order_status'], out_rows),
            updated_dashboard=True,
        )
    def _normalize_ward_name(ward_text: str) -> str:
        text = re.sub(r'\s+', ' ', (ward_text or '').strip())
        text = re.sub(r'\s*-\s*', ' - ', text)
        text = re.sub(r'\s+', ' ', text).strip(' ,.-')
        return text.title()

    def _ward_key(ward_text: str) -> str:
        return re.sub(r'\s+', '', re.sub(r'\s*-\s*', '-', (ward_text or '').strip())).lower()

    def _extract_bed_details(raw_text: str, lead_pattern: str) -> Dict[str, str]:
        raw_text = re.sub(r'\s+', ' ', (raw_text or '').strip())
        body = re.sub(lead_pattern, '', raw_text, flags=re.IGNORECASE).strip(' ,.-')
        bed_number = ''
        bed_match = re.search(r'\b([A-Za-z0-9-]*\d[A-Za-z0-9-]*)\b', body)
        if bed_match:
            bed_number = bed_match.group(1).replace(' ', '-').upper().strip()
        if not bed_number:
            bid_match = re.search(r'\bbed(?:\s*(?:no|number|id))?\s*[:#-]?\s*([A-Za-z0-9-]+)\b', raw_text, re.IGNORECASE)
            if bid_match:
                bed_number = bid_match.group(1).replace(' ', '-').upper().strip()
        ward = ''
        ward_match = re.search(r'\bin\s+(.+)$', body, re.IGNORECASE)
        if ward_match:
            ward = ward_match.group(1).strip(' ,.-')
        if not ward and bed_match:
            ward = re.sub(re.escape(bed_match.group(1)), '', body, flags=re.IGNORECASE).strip(' ,.-')
        return {'bed_number': bed_number, 'ward': _normalize_ward_name(ward) if ward else ''}

    if intent == 'REMOVE_BED':
        parsed = _extract_bed_details(message, r'^\s*(?:remove(?:\s+(?:a|the|new))?\s+bed|delete(?:\s+a)?\s+bed)\s*')
        bed_number = parsed['bed_number']
        ward = parsed['ward']
        if not bed_number:
            return _response(
                True,
                'Please provide bed number. Example: remove a bed BED-050 in General Ward - A',
                requires_input=True,
                missing_fields=['bed_number'],
            )
        row = conn.execute(
            'SELECT id, bed_number, ward_name, status FROM beds WHERE lower(trim(bed_number)) = lower(trim(?)) ORDER BY id DESC LIMIT 1',
            (bed_number,),
        ).fetchone()
        if not row or (ward and _ward_key(row['ward_name']) != _ward_key(ward)):
            ward_out = ward or _normalize_ward_name((row['ward_name'] if row else '') or '')
            return _response(
                True,
                f'{bed_number} was not found in {ward_out or "the specified ward"}.',
                'table',
                table=_table(['bed_number', 'ward', 'action', 'status'], [[bed_number, ward_out or '-', 'Remove', 'Not Found']]),
            )
        current_ward = _normalize_ward_name(row['ward_name'] or '')
        status_text = str(row['status'] or '').strip()
        if status_text.lower() == 'occupied':
            return _response(
                True,
                f'Cannot remove {bed_number} because it is currently occupied.',
                'table',
                table=_table(['bed_number', 'ward', 'action', 'status'], [[bed_number, current_ward, 'Remove', 'Occupied']]),
            )
        conn.execute('DELETE FROM beds WHERE id = ?', (row['id'],))
        _log_admin_audit('BED_REMOVED', 'beds', row['id'], f'bed={bed_number}, ward={current_ward}')
        return _response(
            True,
            'Bed removed successfully',
            'table',
            table=_table(['bed_number', 'ward', 'action', 'status'], [[bed_number, current_ward, 'Remove', 'Deleted']]),
            updated_dashboard=True,
        )

    if intent == 'ADD_BED':
        parsed = _extract_bed_details(message, r'^\s*(?:add(?:\s+a)?(?:\s+new)?\s+bed|create\s+bed|insert\s+bed)\s*')
        bed_number = parsed['bed_number']
        ward = parsed['ward']

        if not bed_number or not ward:
            return _response(
                True,
                'Please provide bed number and ward. Example: Add a new bed BED-010 in General Ward - A',
                requires_input=True,
                missing_fields=['bed_number', 'ward'],
            )

        dup = conn.execute('SELECT id FROM beds WHERE lower(trim(bed_number)) = lower(trim(?)) LIMIT 1', (bed_number,)).fetchone()
        if dup:
            return _response(False, f'Bed {bed_number} already exists.')

        cur = conn.execute('INSERT INTO beds (ward_name, bed_number, status) VALUES (?, ?, ?)', (ward, bed_number, 'Available'))
        _log_admin_audit('BED_ADDED', 'beds', cur.lastrowid, f'bed={bed_number}, ward={ward}')
        return _response(
            True,
            'Bed added successfully',
            'table',
            table=_table(['bed_number', 'ward', 'status'], [[bed_number, ward, 'Available']]),
            updated_dashboard=True,
        )

    if intent == 'FILTER_DOCTORS_BY_DEPARTMENT':
        dept = _resolve_department(conn, message)
        if not dept:
            return _response(True, 'Please specify a valid department. Example: show doctors available in Neurology today.', requires_input=True, missing_fields=['department'])
        dept_name = str(dept.get('name') or '').strip()
        today_name = datetime.now().strftime('%A')
        da_cols = _table_columns(conn, 'doctor_availability')
        has_doctor_availability = bool(da_cols)

        if has_doctor_availability:
            rows = conn.execute(
                '''
                SELECT
                    d.id AS doctor_id,
                    COALESCE(d.full_name, d.name, '-') AS doctor_name,
                    COALESCE(dep.name, d.department, '-') AS department,
                    COALESCE(d.specialization, '-') AS specialization,
                    COALESCE(d.availability_status, 'Unknown') AS availability,
                    TRIM(COALESCE(da.shift, '') || CASE WHEN da.start_time IS NOT NULL AND da.end_time IS NOT NULL THEN ' (' || da.start_time || ' - ' || da.end_time || ')' ELSE '' END) AS shift_time
                FROM doctors d
                JOIN departments dep ON dep.id = d.department_id
                LEFT JOIN doctor_availability da
                  ON da.doctor_id = d.id
                 AND lower(trim(da.available_day)) = lower(trim(?))
                 AND COALESCE(da.leave_status, 0) = 0
                WHERE lower(trim(dep.name)) = lower(trim(?))
                  AND lower(trim(COALESCE(d.availability_status, 'available'))) = 'available'
                  AND da.id IS NOT NULL
                ORDER BY COALESCE(d.full_name, d.name, '-')
                ''',
                (today_name, dept_name),
            ).fetchall()
        else:
            rows = conn.execute(
                '''
                SELECT
                    d.id AS doctor_id,
                    COALESCE(d.full_name, d.name, '-') AS doctor_name,
                    COALESCE(dep.name, d.department, '-') AS department,
                    COALESCE(d.specialization, '-') AS specialization,
                    COALESCE(d.availability_status, 'Unknown') AS availability,
                    TRIM(COALESCE(d.shift_start, '') || CASE WHEN d.shift_end IS NOT NULL THEN ' - ' || d.shift_end ELSE '' END) AS shift_time
                FROM doctors d
                JOIN departments dep ON dep.id = d.department_id
                WHERE lower(trim(dep.name)) = lower(trim(?))
                  AND lower(trim(COALESCE(d.availability_status, 'available'))) = 'available'
                ORDER BY COALESCE(d.full_name, d.name, '-')
                ''',
                (dept_name,),
            ).fetchall()

        if not rows:
            return _response(True, f'No doctors available in {dept_name} today.')
        return _response(
            True,
            f'Available doctors in {dept_name} today',
            'table',
            table=_table(
                ['doctor_id', 'doctor_name', 'department', 'specialization', 'availability', 'shift_time'],
                [
                    [
                        r['doctor_id'],
                        _normalize_doctor_name(r['doctor_name']),
                        r['department'],
                        r['specialization'],
                        r['availability'],
                        r['shift_time'] or '-',
                    ]
                    for r in rows
                ],
            ),
        )

    if intent == 'MANAGE_DOCTORS':
        rows = conn.execute(
            '''
            SELECT
                d.id AS doctor_id,
                COALESCE(d.full_name, d.name, '-') AS doctor_name,
                COALESCE(dep.name, d.department, '-') AS department,
                COALESCE(d.specialization, '-') AS specialization,
                COALESCE(d.availability_status, 'Unknown') AS availability,
                COUNT(a.id) AS patients_count
            FROM doctors d
            LEFT JOIN departments dep ON dep.id = d.department_id
            LEFT JOIN appointments a ON a.doctor_id = d.id
            GROUP BY d.id, COALESCE(d.full_name, d.name, '-'), COALESCE(dep.name, d.department, '-'), COALESCE(d.specialization, '-'), COALESCE(d.availability_status, 'Unknown')
            ORDER BY COALESCE(dep.name, d.department, '-'), COALESCE(d.full_name, d.name, '-')
            ''',
        ).fetchall()
        return _response(
            True,
            'Doctor Management List. You can also ask: add doctor, update doctor, delete doctor, view doctor schedule.',
            'table' if rows else 'text',
            table=_table(
                ['doctor_id', 'doctor_name', 'department', 'specialization', 'availability', 'patients_count'],
                [[r['doctor_id'], r['doctor_name'], r['department'], r['specialization'], r['availability'], r['patients_count']] for r in rows],
            ) if rows else None,
        )

    if intent == 'MANAGE_PATIENTS':
        rows = conn.execute(
            '''
            SELECT
                p.id AS patient_id,
                COALESCE(p.full_name, p.name, '-') AS patient_name,
                COALESCE(p.age, '-') AS age,
                COALESCE(p.gender, '-') AS gender,
                COALESCE(p.status, '-') AS status,
                COALESCE(d.full_name, d.name, '-') AS assigned_doctor,
                COALESCE(dep.name, p.department, '-') AS department
            FROM patients p
            LEFT JOIN doctors d ON d.id = p.assigned_doctor_id
            LEFT JOIN departments dep ON dep.id = d.department_id
            ORDER BY COALESCE(p.full_name, p.name, '-')
            LIMIT 300
            ''',
        ).fetchall()
        return _response(
            True,
            'Patient Management List.' if rows else 'No patients found.',
            'table' if rows else 'text',
            table=_table(
                ['patient_id', 'patient_name', 'age', 'gender', 'status', 'assigned_doctor', 'department'],
                [[r['patient_id'], r['patient_name'], r['age'], r['gender'], r['status'], r['assigned_doctor'], r['department']] for r in rows],
            ) if rows else None,
        )

    if intent == 'VIEW_DEPARTMENTS':
        rows = conn.execute(
            '''
            SELECT
                d.id AS department_id,
                d.name AS department_name,
                COALESCE(d.department_code, '-') AS department_code,
                COUNT(DISTINCT doc.id) AS doctors_count,
                COUNT(DISTINCT p.id) AS patients_count
            FROM departments d
            LEFT JOIN doctors doc ON doc.department_id = d.id
            LEFT JOIN patients p ON p.assigned_doctor_id = doc.id
            GROUP BY d.id, d.name, COALESCE(d.department_code, '-')
            ORDER BY d.name
            ''',
        ).fetchall()
        return _response(
            True,
            'Departments list.' if rows else 'No departments found.',
            'table' if rows else 'text',
            table=_table(
                ['department_id', 'department_name', 'department_code', 'doctors_count', 'patients_count'],
                [[r['department_id'], r['department_name'], r['department_code'], r['doctors_count'], r['patients_count']] for r in rows],
            ) if rows else None,
        )

    if intent == 'BED_AVAILABILITY':
        rows = get_all_beds()
        def _row_val(r, key, default='-'):
            if isinstance(r, dict):
                return r.get(key, default)
            try:
                return r[key] if key in r.keys() else default
            except Exception:
                return default
        return _response(
            True,
            'Bed availability.' if rows else 'No bed data available.',
            'table' if rows else 'text',
            table=_table(
                ['bed_id', 'ward', 'bed_number', 'status', 'patient_name'],
                [[_row_val(r, 'id'), _row_val(r, 'ward_name'), _row_val(r, 'bed_number'), _row_val(r, 'status'), _row_val(r, 'patient_name')] for r in rows],
            ) if rows else None,
        )

    if intent == 'LAB_REPORTS':
        lr_cols = _table_columns(conn, 'lab_reports')
        ltr_cols = _table_columns(conn, 'lab_test_requests')
        p_cols = _table_columns(conn, 'patients')

        patient_name_expr = "COALESCE(ltr.patient_name, '-')"
        if 'full_name' in p_cols and 'name' in p_cols:
            patient_name_expr = "COALESCE(p.full_name, p.name, ltr.patient_name, '-')"
        elif 'full_name' in p_cols:
            patient_name_expr = "COALESCE(p.full_name, ltr.patient_name, '-')"
        elif 'name' in p_cols:
            patient_name_expr = "COALESCE(p.name, ltr.patient_name, '-')"

        test_name_expr = "COALESCE(ltr.test_type, 'Medical Report')"
        if 'test_name' in lr_cols:
            test_name_expr = "COALESCE(lr.test_name, ltr.test_type, 'Medical Report')"

        result_expr_parts = []
        for col in ['result_value', 'result_summary', 'remarks', 'report_content']:
            if col in lr_cols:
                result_expr_parts.append(f"NULLIF(TRIM(lr.{col}), '')")
        result_expr = f"COALESCE({', '.join(result_expr_parts)}, '-')" if result_expr_parts else "'-'"

        status_expr_parts = []
        for col in ['report_status', 'status']:
            if col in lr_cols:
                status_expr_parts.append(f"NULLIF(TRIM(lr.{col}), '')")
        for col in ['workflow_status', 'result_status']:
            if col in ltr_cols:
                status_expr_parts.append(f"NULLIF(TRIM(ltr.{col}), '')")
        status_expr = f"COALESCE({', '.join(status_expr_parts)}, 'Pending')" if status_expr_parts else "'Pending'"

        date_expr_parts = []
        for col in ['generated_at', 'uploaded_at', 'created_at']:
            if col in lr_cols:
                date_expr_parts.append(f"lr.{col}")
        for col in ['report_ready_at', 'result_entered_at', 'requested_date', 'created_at']:
            if col in ltr_cols:
                date_expr_parts.append(f"ltr.{col}")
        date_expr = f"COALESCE({', '.join(date_expr_parts)}, '-')" if date_expr_parts else "'-'"

        sql = f'''
            SELECT
                lr.id AS report_id,
                {patient_name_expr} AS patient_name,
                {test_name_expr} AS test_name,
                {result_expr} AS result,
                {status_expr} AS status,
                {date_expr} AS report_date
            FROM lab_reports lr
            LEFT JOIN lab_test_requests ltr ON ltr.id = lr.lab_test_request_id
            LEFT JOIN patients p ON p.id = ltr.patient_id
            ORDER BY datetime({date_expr}) DESC, lr.id DESC
            LIMIT 400
        '''
        rows = conn.execute(sql).fetchall()
        if not rows:
            return _response(True, 'No lab reports available.')
        return _response(
            True,
            'Lab Reports List',
            'table',
            table=_table(
                ['report_id', 'patient_name', 'test_name', 'result', 'status', 'report_date'],
                [[r['report_id'], r['patient_name'], r['test_name'], r['result'], r['status'], r['report_date']] for r in rows],
            ),
        )

    if intent == 'ADD_DEPARTMENT':
        name = re.sub(r'.*add department', '', message, flags=re.IGNORECASE).strip()
        if not name:
            return _response(True, 'Please provide department name.', requires_input=True, missing_fields=['department_name'])
        code = 'DEP-' + re.sub(r'[^A-Z0-9]', '', name.upper())[:6]
        out = create_department(code, name, admin_user_id=user_id)
        return _response(bool(out.get('success')), out.get('message', 'Department operation completed.'), 'confirmation' if out.get('success') else 'text', updated_dashboard=bool(out.get('success')))

    if intent in ['ADD_DOCTOR', 'UPDATE_DOCTOR', 'DELETE_DOCTOR']:
        if intent == 'ADD_DOCTOR':
            raw = re.sub(r'\s+', ' ', (message or '').strip())

            def _to_hm(hour: str, minute: str, meridiem: str) -> str:
                h = int(hour)
                m = int(minute or '0')
                ap = (meridiem or '').strip().lower()
                if ap == 'pm' and h != 12:
                    h += 12
                if ap == 'am' and h == 12:
                    h = 0
                return f'{h:02d}:{m:02d}'

            lead = re.search(r'^\s*(?:add(?:\s+a)?(?:\s+new)?\s+doctor|create\s+doctor|register\s+doctor)\s+(.+)$', raw, re.IGNORECASE)
            body = lead.group(1).strip() if lead else re.sub(r'^\s*add\s+doctor\s*', '', raw, flags=re.IGNORECASE).strip()

            # Parse department from DB names first (dynamic extraction from query).
            dep = _resolve_department(conn, raw)
            dep_name = dep['name'] if dep else ''

            # Fallback: explicit "in <department>" phrase.
            if not dep_name:
                dep_match = re.search(r'\bin\s+([A-Za-z][A-Za-z\s&/-]{1,60}?)(?:\s+department\b|,|$)', body, re.IGNORECASE)
                if dep_match:
                    dep_name = dep_match.group(1).strip().title()

            # Doctor name: from command body up to "in <department>" / ", specialization" / ", shift".
            name_part = body
            for marker in [r'\bin\s+[A-Za-z]', r',\s*speciali[sz]ation\b', r'\bspeciali[sz]ation\b', r',\s*shift\b', r'\bshift\b']:
                mm = re.search(marker, name_part, re.IGNORECASE)
                if mm:
                    name_part = name_part[:mm.start()].strip(' ,')
                    break
            name = re.sub(r'^\s*(?:dr\.?\s*)+', 'Dr. ', name_part, flags=re.IGNORECASE).strip()
            if not name:
                return _response(True, 'Please provide doctor name. Example: add doctor Dr. Meena Priya in Cardiology', requires_input=True, missing_fields=['doctor_name'])

            # Specialization (optional in prompt, mandatory in extraction output).
            spec = ''
            sm = re.search(r'\bspeciali[sz]ation\s*[:\-]?\s*([A-Za-z][A-Za-z\s&/-]{1,80})', raw, re.IGNORECASE)
            if sm:
                spec = sm.group(1).strip().title()
            if not spec and dep_name:
                spec = dep_name
            if not spec:
                spec = 'General Physician'

            # Shift parsing: supports "09:00 to 17:00" and "9 AM to 3 PM".
            st, en = parse_shift_from_text(raw)
            if not st or not en:
                ampm = re.search(r'(\d{1,2})(?::(\d{2}))?\s*(am|pm)\s*(?:to|-)\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)', raw, re.IGNORECASE)
                if ampm:
                    st = _to_hm(ampm.group(1), ampm.group(2), ampm.group(3))
                    en = _to_hm(ampm.group(4), ampm.group(5), ampm.group(6))
            if not st or not en:
                st, en = '09:00', '17:00'

            if not dep_name:
                return _response(True, 'Please provide department name. Example: add doctor Dr. Ravi in Neurology', requires_input=True, missing_fields=['department'])
            dep = conn.execute('SELECT id, name FROM departments WHERE lower(name) = ?', (dep_name.lower(),)).fetchone()
            if not dep:
                dep_code = 'DEP-' + re.sub(r'[^A-Z0-9]', '', dep_name.upper())[:6]
                dep_out = create_department(dep_code, dep_name, admin_user_id=user_id)
                if not dep_out.get('success') and 'already exists' not in str(dep_out.get('message', '')).lower():
                    return _response(False, dep_out.get('message', 'Unable to create department.'))
                dep = conn.execute('SELECT id, name FROM departments WHERE lower(name) = ?', (dep_name.lower(),)).fetchone()
                if not dep:
                    return _response(False, 'Department not found and could not be created.')

            dup = conn.execute('SELECT id FROM doctors WHERE lower(trim(full_name)) = lower(trim(?))', (name,)).fetchone()
            if dup:
                return _response(False, 'Duplicate doctor exists.')
            nid = conn.execute('SELECT COALESCE(MAX(id),0)+1 FROM doctors').fetchone()[0]
            uname = f"doc{re.sub(r'[^a-z0-9]','',name.lower())[:10]}{nid}"
            mail = f"{uname}@hospital.local"
            conn.execute('INSERT INTO users(username,password,email,role,full_name,contact,is_active) VALUES(?,?,?,?,?,?,1)', (uname, generate_password_hash(secrets.token_urlsafe(32)), mail, 'Doctor', name, 'Unknown'))
            uid = conn.execute('SELECT id FROM users WHERE username = ?', (uname,)).fetchone()[0]
            conn.execute(
                'INSERT INTO doctors(doctor_id,name,full_name,gender,age,specialization,qualification,years_of_experience,phone,email,consultation_fee,shift_start,shift_end,availability_status,room_number,department_id,department,schedule,license_number,user_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (
                    f'DOC{nid:04d}',
                    name,
                    name,
                    'Prefer not to say',
                    35,
                    spec,
                    'MBBS, MD',
                    7,
                    f'9411{nid:06d}',
                    mail,
                    700.0,
                    st,
                    en,
                    'Available',
                    f'{dep["id"]}-N{nid}',
                    dep['id'],
                    dep['name'],
                    f'{st}-{en}',
                    f'IMC-{70000+nid}',
                    uid,
                ),
            )
            _log_admin_audit('DOCTOR_ADDED', 'doctors', nid, f'name={name}, department={dep["name"]}')
            return _response(
                True,
                f'Doctor added successfully: {_normalize_doctor_name(name)}',
                'table',
                table=_table(
                    ['doctor_id', 'doctor_name', 'department_name', 'specialization', 'shift_start', 'shift_end', 'status'],
                    [[nid, _normalize_doctor_name(name), dep['name'], spec, _format_time_for_ui(st), _format_time_for_ui(en), 'Active']],
                ),
                updated_dashboard=True,
            )

        did = _extract_id(message)
        if not did:
            return _response(True, 'Please provide doctor_id.', requires_input=True, missing_fields=['doctor_id'])
        d = conn.execute('SELECT id, user_id FROM doctors WHERE id = ?', (did,)).fetchone()
        if not d:
            return _response(False, 'Doctor not found.')
        if intent == 'DELETE_DOCTOR':
            conn.execute('DELETE FROM doctors WHERE id = ?', (did,))
            if d['user_id']:
                conn.execute('DELETE FROM users WHERE id = ?', (d['user_id'],))
            _log_admin_audit('DOCTOR_DELETED', 'doctors', did, f'doctor_id={did}')
            return _response(True, f'Doctor #{did} removed.', 'confirmation', updated_dashboard=True)
        st, en = parse_shift_from_text(message)
        if not st or not en:
            return _response(True, 'Provide shift HH:MM to HH:MM.', requires_input=True, missing_fields=['shift_start', 'shift_end'])
        out = update_doctor_shift(did, shift_start=st, shift_end=en, admin_user_id=user_id)
        return _response(bool(out.get('success')), out.get('message', 'Doctor updated.'), 'confirmation' if out.get('success') else 'text', updated_dashboard=bool(out.get('success')))

    if intent in ['VIEW_APPOINTMENTS', 'APPROVE_APPOINTMENT', 'CANCEL_APPOINTMENT', 'RESCHEDULE_APPOINTMENT']:
        if intent == 'VIEW_APPOINTMENTS':
            today_only = 'today' in low
            rows = list_appointments_for_admin({'today': today_only} if today_only else {})
            if not rows:
                return _response(
                    True,
                    'No appointments found for today across all departments and doctors.' if today_only else 'No appointments found.',
                )
            return _response(
                True,
                "Today's appointments across all departments and doctors" if today_only else 'Appointments.',
                'table',
                table=_table(
                    ['appointment_id', 'patient_name', 'patient_id', 'department_name', 'doctor_name', 'specialization', 'appointment_date', 'appointment_time', 'status'],
                    [
                        [
                            r.get('appointment_id') or r.get('id'),
                            r.get('patient_name') or '-',
                            r.get('patient_id') or '-',
                            r.get('department_name') or r.get('department') or '-',
                            _normalize_doctor_name(r.get('doctor_name') or '-'),
                            r.get('specialization') or '-',
                            r.get('appointment_date') or '-',
                            _format_time_for_ui(r.get('appointment_time') or ''),
                            r.get('status') or '-',
                        ]
                        for r in rows
                    ],
                ),
            )
        aid = _extract_id(message)
        if not aid:
            return _response(True, 'Please provide appointment_id.', requires_input=True, missing_fields=['appointment_id'])
        if intent == 'APPROVE_APPOINTMENT':
            out = admin_update_appointment(aid, status='Approved', admin_user_id=user_id)
        elif intent == 'CANCEL_APPOINTMENT':
            out = admin_update_appointment(aid, status='Cancelled', admin_user_id=user_id)
        else:
            d = _extract_date(message)
            t = _extract_time(message)
            if not d or not t:
                return _response(True, 'Provide date and time as YYYY-MM-DD HH:MM', requires_input=True, missing_fields=['appointment_date', 'appointment_time'])
            out = admin_update_appointment(aid, appointment_date=d, appointment_time=t, status='Rescheduled', admin_user_id=user_id)
        return _response(bool(out.get('success')), out.get('message', 'Appointment updated.'), 'confirmation' if out.get('success') else 'text', updated_dashboard=bool(out.get('success')))

    if intent == 'VIEW_PATIENT_HISTORY':
        token = re.sub(r'.*history', '', message, flags=re.IGNORECASE).strip()
        if not token:
            return _response(True, 'Please provide patient name or ID.', requires_input=True, missing_fields=['patient_query'])
        snap = get_patient_history_snapshot(token)
        if not snap:
            return _response(False, 'Patient not found.')
        rows = []
        for a in snap.get('appointments', [])[:12]:
            rows.append(['appointment', a.get('appointment_date'), a.get('appointment_time'), a.get('doctor_name'), a.get('status')])
        for r in snap.get('reports', [])[:12]:
            rows.append(['report', r.get('report_date'), '-', r.get('title'), r.get('status')])
        return _response(True, 'Patient history.', 'table', table=_table(['type', 'date', 'time', 'details', 'status'], rows))

    if intent == 'VIEW_DOCTOR_WORKLOAD':
        rows = list_doctors_with_load()
        return _response(True, 'Doctor workload.', 'table', table=_table(['doctor_name', 'department', 'today_appointments', 'pending_appointments', 'completed_consultations'], [[r.get('full_name'), r.get('department'), r.get('today_appointments', 0), r.get('pending_appointments', 0), r.get('completed_consultations', 0)] for r in rows]))

    if intent == 'SYSTEM_REPORTS':
        total_patients = conn.execute('SELECT COUNT(*) FROM patients').fetchone()[0]
        total_doctors = conn.execute('SELECT COUNT(*) FROM doctors').fetchone()[0]
        today_appts = conn.execute(
            "SELECT COUNT(*) FROM appointments WHERE date(appointment_date) = date('now','localtime')"
        ).fetchone()[0]
        available_beds = conn.execute(
            "SELECT COUNT(*) FROM beds WHERE lower(trim(COALESCE(status,''))) = 'available'"
        ).fetchone()[0]
        occupied_beds = conn.execute(
            "SELECT COUNT(*) FROM beds WHERE lower(trim(COALESCE(status,''))) = 'occupied'"
        ).fetchone()[0]
        critical_items = conn.execute(
            '''
            SELECT COUNT(*)
            FROM inventory_items
            WHERE CAST(COALESCE(quantity, 0) AS INTEGER) <= CAST(COALESCE(NULLIF(reorder_level, 0), NULLIF(min_stock_level, 0), 10) AS INTEGER)
            '''
        ).fetchone()[0]
        rows = [
            ['Total Patients', total_patients],
            ['Total Doctors', total_doctors],
            ['Today Appointments', today_appts],
            ['Available Beds', available_beds],
            ['Occupied Beds', occupied_beds],
            ['Critical Inventory Items', critical_items],
        ]
        return _response(True, 'System Reports', 'table', table=_table(['report_type', 'value'], rows))

    if intent == 'LATEST_ACTIVITY_LOGS':
        rows = fetch_audit_logs(limit=10, conn=conn)
        if not rows:
            return _response(True, 'No activity logs found.')
        return _response(
            True,
            'Latest Activities',
            'table',
            table=_table(
                ['log_id', 'user_name', 'role', 'action', 'module', 'timestamp'],
                [[r.get('log_id'), r.get('user_name'), r.get('role'), r.get('action'), r.get('module'), r.get('timestamp')] for r in rows],
            ),
        )

    if intent == 'MODULE_BASED_LOGS':
        module_filter = None
        module_label = None
        if re.search(r'\blab\b', low):
            module_filter = 'Lab'
            module_label = 'Lab'
        elif re.search(r'\binventory\b', low):
            module_filter = 'Inventory'
            module_label = 'Inventory'
        elif re.search(r'\bappointment\b', low):
            module_filter = 'Appointment'
            module_label = 'Appointment'
        elif re.search(r'\bbed\b', low):
            module_filter = 'Bed'
            module_label = 'Bed'

        if not module_filter:
            return _response(True, 'Please specify module logs: lab, inventory, appointment, or bed.', requires_input=True, missing_fields=['module'])

        rows = fetch_audit_logs(module_filter=module_filter, limit=400, conn=conn)
        if not rows:
            return _response(True, f'No {module_label} logs found.')
        return _response(
            True,
            f'{module_label} Logs',
            'table',
            table=_table(
                ['log_id', 'user_name', 'role', 'action', 'module', 'timestamp'],
                [[r.get('log_id'), r.get('user_name'), r.get('role'), r.get('action'), r.get('module'), r.get('timestamp')] for r in rows],
            ),
        )

    if intent == 'AUDIT_LOGS':
        role_filter = None
        if re.search(r'\bpatient\b.*\baudit', low) or re.search(r'\baudit\b.*\bpatient', low):
            role_filter = 'Patient'
        elif re.search(r'\bdoctor\b.*\baudit', low) or re.search(r'\baudit\b.*\bdoctor', low):
            role_filter = 'Doctor'
        elif re.search(r'\badmin(?:istrator)?\b.*\baudit', low) or re.search(r'\baudit\b.*\badmin(?:istrator)?', low):
            role_filter = 'Admin'
        elif re.search(r'\blab(?:\s+assistant)?\b.*\baudit', low) or re.search(r'\baudit\b.*\blab(?:\s+assistant)?', low):
            role_filter = 'Lab Assistant'

        today_only = 'today' in low
        user_filter = ''
        um = re.search(r'\b(?:for|user)\s+([A-Za-z][A-Za-z0-9 ._-]{1,80})$', message.strip(), re.IGNORECASE)
        if um:
            user_filter = um.group(1).strip()
            if user_filter.lower() in {'patient', 'doctor', 'admin', 'administrator', 'lab', 'lab assistant'}:
                user_filter = ''

        rows = fetch_audit_logs(
            role_filter=role_filter,
            today_only=today_only,
            user_filter=user_filter or None,
            limit=400,
            conn=conn,
        )
        if not rows:
            if user_filter:
                return _response(True, f'No audit logs found for {user_filter}.')
            if today_only:
                return _response(True, 'No audit logs found for today.')
            if role_filter:
                return _response(True, f'No {role_filter} audit logs found.')
            return _response(True, 'No audit logs found.')
        return _response(
            True,
            'Audit Logs',
            'table',
            table=_table(
                ['log_id', 'user_name', 'role', 'action', 'module', 'timestamp'],
                [[r.get('log_id'), r.get('user_name'), r.get('role'), r.get('action'), r.get('module'), r.get('timestamp')] for r in rows],
            ),
        )

    if intent == 'VIEW_SYSTEM_ANALYTICS':
        stats = get_admin_analytics()
        return _response(True, 'System statistics.', 'table', table=_table(['metric', 'value'], [[k, v] for k, v in stats.items()]))

    if intent in ['VIEW_LOW_STOCK', 'MANAGE_INVENTORY']:
        if 'add stock' in low or 'update stock' in low:
            item_id = _extract_id(message)
            qty_m = re.search(r'(?:qty|quantity|to)\s*(\d+)', low)
            if not item_id or not qty_m:
                return _response(True, 'Provide item_id and quantity.', requires_input=True, missing_fields=['item_id', 'quantity'])
            qty = int(qty_m.group(1))
            conn.execute(
                """
                UPDATE inventory_items
                SET quantity = ?,
                    last_updated = ?,
                    availability_status = CASE
                        WHEN ? <= COALESCE(NULLIF(reorder_level, 0), NULLIF(min_stock_level, 0), 10) THEN 'Critical'
                        WHEN ? <= COALESCE(NULLIF(reorder_level, 0), NULLIF(min_stock_level, 0), 10) + 5 THEN 'Warning'
                        ELSE 'Normal'
                    END,
                    reorder_level = COALESCE(NULLIF(reorder_level, 0), NULLIF(min_stock_level, 0), 10)
                WHERE id = ?
                """,
                (qty, _now(), qty, qty, item_id),
            )
            return _response(True, f'Stock updated for item #{item_id}.', 'confirmation', updated_dashboard=True)
        if 'supplier' in low:
            rows = conn.execute('SELECT supplier_name, contact_person, phone, email, city FROM suppliers ORDER BY supplier_name').fetchall()
            if rows:
                _persist_ctx(
                    conn,
                    'admin',
                    user_id,
                    ctx,
                    {
                        'state': 'WAITING_FOR_SUPPLIER_SELECTION',
                        'supplier_candidates': [r['supplier_name'] for r in rows],
                    },
                )
            return _response(
                True,
                'Supplier list. Please select a supplier using: select supplier <name>' if rows else 'No suppliers found.',
                'table' if rows else 'text',
                table=_table(['supplier_name', 'contact_person', 'phone', 'email', 'city'], [[r['supplier_name'], r['contact_person'], r['phone'], r['email'], r['city']] for r in rows]) if rows else None,
                requires_input=bool(rows),
                missing_fields=['supplier_name'] if rows else [],
            )
        rows = get_inventory_alerts(limit=50)
        if rows:
            return _response(True, 'Low stock items.', 'table', table=_table(['item_name', 'stock_level', 'reorder_level', 'status'], [[r.get('item_name'), r.get('stock_level'), r.get('reorder_level'), r.get('status')] for r in rows]))
        stock = conn.execute('SELECT id, item_name, quantity, unit, min_stock_level, max_stock_level, availability_status, expiry_date FROM inventory_items ORDER BY item_name LIMIT 60').fetchall()
        return _response(True, 'Inventory stock.' if stock else 'No inventory data.', 'table' if stock else 'text', table=_table(['item_id', 'item_name', 'quantity', 'unit', 'min_stock', 'max_stock', 'status', 'expiry_date'], [[r['id'], r['item_name'], r['quantity'], r['unit'], r['min_stock_level'], r['max_stock_level'], r['availability_status'], r['expiry_date']] for r in stock]) if stock else None)

    if intent == 'VIEW_NOTIFICATIONS':
        rows = conn.execute("SELECT title, category, message, created_at, is_read FROM notifications WHERE audience_role = 'Administrator' OR user_id = ? ORDER BY created_at DESC LIMIT 30", (user_id,)).fetchall()
        return _response(True, 'Admin notifications.' if rows else 'No notifications found.', 'table' if rows else 'text', table=_table(['title', 'category', 'message', 'created_at', 'status'], [[r['title'], r['category'], r['message'], r['created_at'], 'Read' if r['is_read'] else 'Unread'] for r in rows]) if rows else None)

    return _response(True, 'Try: add doctor, appointments today, patient history, low stock, doctor workload.')


def _resolve_lab_appt_ref(conn, message: str) -> Optional[str]:
    ref, appt_id = _extract_lab_appointment_ref_or_id(message)
    if ref:
        return ref
    if appt_id:
        row = conn.execute('SELECT appointment_ref FROM lab_appointments WHERE id = ? LIMIT 1', (appt_id,)).fetchone()
        if row:
            return row['appointment_ref']
    return None


def _handle_lab_slot_and_package_intents(conn, user_id: int, message: str, intent: str, actor_role: str):
    low = (message or '').lower()

    if intent == 'VIEW_AVAILABLE_LAB_SLOTS':
        requested_date = _extract_date(message)
        if requested_date:
            rows = conn.execute(
                '''
                SELECT slot_id, slot_date, slot_time, COALESCE(lab_room, 'LAB-COUNTER-1') AS lab_counter, status
                FROM lab_slots
                WHERE lower(COALESCE(status, 'available')) = 'available'
                  AND date(slot_date) = date(?)
                ORDER BY date(slot_date), time(slot_time), lab_counter
                ''',
                (requested_date,),
            ).fetchall()
            label = _date_to_ddmmyyyy(requested_date)
        else:
            rows = conn.execute(
                '''
                SELECT slot_id, slot_date, slot_time, COALESCE(lab_room, 'LAB-COUNTER-1') AS lab_counter, status
                FROM lab_slots
                WHERE lower(COALESCE(status, 'available')) = 'available'
                  AND date(slot_date) IN (date('now','localtime'), date('now','localtime','+1 day'))
                ORDER BY date(slot_date), time(slot_time), lab_counter
                ''',
            ).fetchall()
            label = 'today/tomorrow'
        if not rows:
            return _response(True, f'No available lab slots found for {label}.')
        return _response(
            True,
            f'Available lab slots for {label}.',
            'table',
            table=_table(
                ['slot_id', 'date', 'time', 'counter', 'status'],
                [[r['slot_id'], _date_to_ddmmyyyy(r['slot_date']), format_time_12hr(r['slot_time']), r['lab_counter'], r['status']] for r in rows],
            ),
        )

    if intent == 'VIEW_BOOKED_LAB_SLOTS':
        rows = conn.execute(
            '''
            SELECT
                la.id AS appointment_id,
                la.appointment_ref,
                p.id AS patient_id,
                p.full_name AS patient_name,
                la.lab_test_request_id,
                ls.slot_date,
                ls.slot_time,
                COALESCE(ls.lab_room, 'LAB-COUNTER-1') AS lab_counter,
                la.status
            FROM lab_appointments la
            JOIN patients p ON p.id = la.patient_id
            JOIN lab_slots ls ON ls.id = la.slot_id
            WHERE lower(COALESCE(la.status, 'booked')) != 'cancelled'
            ORDER BY date(ls.slot_date) DESC, time(ls.slot_time) DESC, la.id DESC
            LIMIT 300
            '''
        ).fetchall()
        if not rows:
            return _response(True, 'No booked lab slots found.')
        return _response(
            True,
            'Booked lab slots.',
            'table',
            table=_table(
                ['appointment_id', 'appointment_ref', 'patient_id', 'patient_name', 'lab_request_id', 'date', 'time', 'counter', 'status'],
                [
                    [
                        r['appointment_id'],
                        r['appointment_ref'],
                        r['patient_id'],
                        r['patient_name'],
                        r['lab_test_request_id'] or '-',
                        _date_to_ddmmyyyy(r['slot_date']),
                        format_time_12hr(r['slot_time']),
                        r['lab_counter'],
                        r['status'],
                    ]
                    for r in rows
                ],
            ),
        )

    if intent == 'BOOK_LAB_SLOT':
        patient_id = _extract_patient_id_for_lab(message)
        lab_request_id = _extract_lab_request_id(message)
        slot_date = _extract_date(message)
        slot_time = _extract_time(message)
        lab_counter = _extract_counter_name(message) or 'LAB-COUNTER-1'
        if not patient_id or not slot_date or not slot_time:
            return _response(
                True,
                'Please provide patient_id, date and time to book lab slot. Example: book lab slot patient 101 on 2026-05-02 at 09:30 in counter 2.',
                requires_input=True,
                missing_fields=[k for k, v in [('patient_id', patient_id), ('slot_date', slot_date), ('slot_time', slot_time)] if not v],
            )
        patient = conn.execute('SELECT id, full_name, assigned_doctor_id FROM patients WHERE id = ? LIMIT 1', (patient_id,)).fetchone()
        if not patient:
            return _response(False, f'Patient {patient_id} not found.')

        if not _slot_is_upcoming(slot_date, slot_time):
            return _response(False, 'Please choose a future date/time for lab slot booking.')

        existing = conn.execute(
            '''
            SELECT id
            FROM lab_slots
            WHERE date(slot_date)=date(?) AND time(slot_time)=time(?) AND lower(COALESCE(lab_room, '')) = lower(?)
              AND lower(COALESCE(status, 'available')) != 'available'
            LIMIT 1
            ''',
            (slot_date, slot_time, lab_counter),
        ).fetchone()
        if existing:
            return _response(False, 'Selected counter and time are already booked. Please choose another slot.')

        out = book_lab_slot(
            patient_id=patient_id,
            slot_date=slot_date,
            slot_time=slot_time,
            lab_room=lab_counter,
            actor_user_id=user_id,
            actor_role=actor_role,
            lab_test_request_id=lab_request_id,
            doctor_id=patient['assigned_doctor_id'],
        )
        if not out.get('success'):
            return _response(False, out.get('message', 'Unable to book lab slot right now.'))

        row = conn.execute(
            '''
            SELECT
                la.appointment_ref,
                p.id AS patient_id,
                p.full_name AS patient_name,
                la.lab_test_request_id,
                ls.slot_date,
                ls.slot_time,
                COALESCE(ls.lab_room, 'LAB-COUNTER-1') AS lab_counter,
                la.status
            FROM lab_appointments la
            JOIN patients p ON p.id = la.patient_id
            JOIN lab_slots ls ON ls.id = la.slot_id
            WHERE la.appointment_ref = ?
            LIMIT 1
            ''',
            (out.get('appointment_ref'),),
        ).fetchone()
        if not row:
            return _response(True, out.get('message', 'Lab slot booked successfully.'), 'confirmation', updated_dashboard=True)
        return _response(
            True,
            'Lab slot booked successfully.',
            'table',
            table=_table(
                ['appointment_ref', 'patient_id', 'patient_name', 'lab_request_id', 'date', 'time', 'counter', 'status'],
                [[row['appointment_ref'], row['patient_id'], row['patient_name'], row['lab_test_request_id'] or '-', _date_to_ddmmyyyy(row['slot_date']), format_time_12hr(row['slot_time']), row['lab_counter'], row['status']]],
            ),
            updated_dashboard=True,
        )

    if intent == 'RESCHEDULE_LAB_SLOT':
        appointment_ref = _resolve_lab_appt_ref(conn, message)
        slot_date = _extract_date(message)
        slot_time = _extract_time(message)
        lab_counter = _extract_counter_name(message) or 'LAB-COUNTER-1'
        if not appointment_ref or not slot_date or not slot_time:
            return _response(
                True,
                'Please provide appointment reference/id, new date, and time to reschedule.',
                requires_input=True,
                missing_fields=[k for k, v in [('appointment_ref', appointment_ref), ('slot_date', slot_date), ('slot_time', slot_time)] if not v],
            )
        if not _slot_is_upcoming(slot_date, slot_time):
            return _response(False, 'Please choose a future date/time for rescheduling.')

        out = reschedule_lab_slot(
            appointment_ref=appointment_ref,
            slot_date=slot_date,
            slot_time=slot_time,
            lab_room=lab_counter,
            actor_user_id=user_id,
            actor_role=actor_role,
        )
        if not out.get('success'):
            return _response(False, out.get('message', 'Unable to reschedule lab slot right now.'))

        row = conn.execute(
            '''
            SELECT
                la.appointment_ref,
                p.full_name AS patient_name,
                la.lab_test_request_id,
                ls.slot_date,
                ls.slot_time,
                COALESCE(ls.lab_room, 'LAB-COUNTER-1') AS lab_counter,
                la.status
            FROM lab_appointments la
            JOIN patients p ON p.id = la.patient_id
            JOIN lab_slots ls ON ls.id = la.slot_id
            WHERE la.appointment_ref = ?
            LIMIT 1
            ''',
            (appointment_ref,),
        ).fetchone()
        if not row:
            return _response(True, out.get('message', 'Lab slot rescheduled.'), 'confirmation', updated_dashboard=True)
        return _response(
            True,
            'Lab slot rescheduled successfully.',
            'table',
            table=_table(
                ['appointment_ref', 'patient_name', 'lab_request_id', 'date', 'time', 'counter', 'status'],
                [[row['appointment_ref'], row['patient_name'], row['lab_test_request_id'] or '-', _date_to_ddmmyyyy(row['slot_date']), format_time_12hr(row['slot_time']), row['lab_counter'], row['status']]],
            ),
            updated_dashboard=True,
        )

    if intent == 'CANCEL_LAB_SLOT':
        appointment_ref = _resolve_lab_appt_ref(conn, message)
        if not appointment_ref:
            return _response(True, 'Please provide lab appointment reference or appointment id to cancel.', requires_input=True, missing_fields=['appointment_ref'])

        out = cancel_lab_slot(appointment_ref=appointment_ref, actor_user_id=user_id, actor_role=actor_role)
        if not out.get('success'):
            return _response(False, out.get('message', 'Unable to cancel lab slot right now.'))
        return _response(
            True,
            'Lab slot cancelled successfully.',
            'table',
            table=_table(['appointment_ref', 'status'], [[appointment_ref, 'Cancelled']]),
            updated_dashboard=True,
        )

    if intent == 'VIEW_PACKAGES':
        rows = conn.execute(
            '''
            SELECT
                lp.id AS package_id,
                lp.package_code,
                lp.package_name,
                GROUP_CONCAT(lpi.test_name, ', ') AS included_tests,
                NULL AS price,
                CASE WHEN COALESCE(lp.is_active, 1) = 1 THEN 'Active' ELSE 'Inactive' END AS status
            FROM lab_packages lp
            LEFT JOIN lab_package_items lpi ON lpi.package_id = lp.id
            GROUP BY lp.id, lp.package_code, lp.package_name, lp.is_active
            ORDER BY lp.package_name
            '''
        ).fetchall()
        if not rows:
            return _response(True, 'No packages available.')
        return _response(
            True,
            'Available lab packages.',
            'table',
            table=_table(
                ['package_id', 'package_code', 'package_name', 'included_tests', 'price', 'status'],
                [[r['package_id'], r['package_code'], r['package_name'], r['included_tests'] or '-', r['price'] or '-', r['status']] for r in rows],
            ),
        )

    if intent == 'CREATE_PACKAGE_REQUEST':
        patient_id = _extract_patient_id_for_lab(message)
        package_name = _extract_package_name(message)
        if not patient_id or not package_name:
            return _response(
                True,
                'Please provide patient_id and package name. Example: create package request patient 101 package Diabetes Package.',
                requires_input=True,
                missing_fields=[k for k, v in [('patient_id', patient_id), ('package_name', package_name)] if not v],
            )

        patient = conn.execute('SELECT id, full_name, assigned_doctor_id FROM patients WHERE id = ? LIMIT 1', (patient_id,)).fetchone()
        if not patient:
            return _response(False, f'Patient {patient_id} not found.')

        package = conn.execute(
            '''
            SELECT id, package_code, package_name
            FROM lab_packages
            WHERE lower(package_name) = lower(?) OR lower(package_code) = lower(?)
            LIMIT 1
            ''',
            (package_name, package_name),
        ).fetchone()
        if not package:
            return _response(False, f'Package "{package_name}" not found.')

        conn.execute(
            '''
            INSERT INTO package_requests(patient_id, package_id, package_name, status, requested_by_user_id, requested_by_role, created_at, updated_at)
            VALUES(?,?,?,?,?,?,?,?)
            ''',
            (patient_id, package['id'], package['package_name'], 'Processing', user_id, actor_role, _now(), _now()),
        )
        package_request_id = conn.execute('SELECT last_insert_rowid() AS id').fetchone()['id']
        conn.commit()
        out = create_test_package(
            patient_id=patient_id,
            package_code=package['package_code'],
            doctor_id=patient['assigned_doctor_id'],
            requested_by_role=actor_role,
            requested_by_user_id=user_id,
        )
        if not out.get('success'):
            conn.execute(
                'UPDATE package_requests SET status = ?, updated_at = ? WHERE id = ?',
                ('Failed', _now(), package_request_id),
            )
            return _response(False, out.get('message', 'Unable to create package request.'))

        tests = out.get('tests') or []
        if tests:
            placeholders = ','.join(['?'] * len(tests))
            conn.execute(
                f'UPDATE lab_test_requests SET package_request_id = ? WHERE test_id IN ({placeholders})',
                [package_request_id, *tests],
            )
        conn.execute(
            'UPDATE package_requests SET linked_test_count = ?, updated_at = ? WHERE id = ?',
            (len(tests), _now(), package_request_id),
        )
        conn.execute(
            'UPDATE package_requests SET status = ?, updated_at = ? WHERE id = ?',
            ('Requested', _now(), package_request_id),
        )

        return _response(
            True,
            'Package request created successfully.',
            'table',
            table=_table(
                ['package_request_id', 'patient_id', 'patient_name', 'package_name', 'linked_tests', 'status'],
                [[package_request_id, patient_id, patient['full_name'], package['package_name'], len(tests), 'Requested']],
            ),
            updated_dashboard=True,
        )

    if intent == 'VIEW_PATIENT_PACKAGE_REQUESTS':
        patient_id = _extract_patient_id_for_lab(message)
        if patient_id:
            rows = conn.execute(
                '''
                SELECT
                    pr.id AS package_request_id,
                    pr.patient_id,
                    p.full_name AS patient_name,
                    pr.package_name,
                    pr.status,
                    pr.linked_test_count,
                    pr.created_at
                FROM package_requests pr
                JOIN patients p ON p.id = pr.patient_id
                WHERE pr.patient_id = ?
                ORDER BY datetime(pr.created_at) DESC, pr.id DESC
                ''',
                (patient_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                '''
                SELECT
                    pr.id AS package_request_id,
                    pr.patient_id,
                    p.full_name AS patient_name,
                    pr.package_name,
                    pr.status,
                    pr.linked_test_count,
                    pr.created_at
                FROM package_requests pr
                JOIN patients p ON p.id = pr.patient_id
                ORDER BY datetime(pr.created_at) DESC, pr.id DESC
                LIMIT 300
                '''
            ).fetchall()
        if not rows:
            return _response(True, 'No patient package requests found.')
        return _response(
            True,
            'Patient package requests.',
            'table',
            table=_table(
                ['package_request_id', 'patient_id', 'patient_name', 'package_name', 'status', 'linked_tests', 'requested_at'],
                [[r['package_request_id'], r['patient_id'], r['patient_name'], r['package_name'], r['status'], r['linked_test_count'] or 0, _datetime_to_ddmmyyyy_12h(r['created_at'])] for r in rows],
            ),
        )

    return None


def _handle_lab(conn, user_id: int, message: str, intent: str):
    low = message.lower()
    slot_or_package = _handle_lab_slot_and_package_intents(conn, user_id, message, intent, actor_role='Lab')
    if slot_or_package is not None:
        return slot_or_package
    if intent == 'LAB_AUDIT_LOGS':
        rows = fetch_audit_logs(role_filter='Lab Assistant', module_filter='Lab', limit=200, conn=conn)
        if not rows:
            rows = fetch_audit_logs(role_filter='Lab Assistant', module_filter='lab_chatbot', limit=200, conn=conn)
        if not rows:
            rows = fetch_audit_logs(role_filter='Lab Assistant', limit=200, conn=conn)
        if not rows:
            return _response(True, 'No lab audit logs found.')
        return _response(
            True,
            'Lab audit logs.',
            'table',
            table=_table(
                ['log_id', 'user_name', 'role', 'action', 'module', 'timestamp'],
                [[r.get('log_id'), r.get('user_name'), r.get('role'), r.get('action'), r.get('module'), r.get('timestamp')] for r in rows],
            ),
        )
    if intent == 'UNREAD_NOTIFICATIONS':
        rows = conn.execute(
            '''
            SELECT
                id AS notification_id,
                title,
                message,
                created_at,
                CASE WHEN COALESCE(is_read, 0) = 0 THEN 'Unread' ELSE 'Read' END AS status
            FROM notifications
            WHERE user_id = ?
              AND COALESCE(is_read, 0) = 0
            ORDER BY datetime(created_at) DESC, id DESC
            LIMIT 100
            ''',
            (user_id,),
        ).fetchall()
        if not rows:
            return _response(True, 'No unread notifications.')
        return _response(
            True,
            'Unread notifications.',
            'table',
            table=_table(
                ['notification_id', 'title', 'message', 'created_at', 'status'],
                [[r['notification_id'], r['title'], r['message'], r['created_at'], r['status']] for r in rows],
            ),
        )

    if intent == 'READY_REPORTS_TODAY':
        ltr_cols = _table_columns(conn, 'lab_test_requests')
        completed_time_expr_parts = []
        for col in ['delivered_at', 'report_ready_at', 'updated_at', 'requested_date']:
            if col in ltr_cols:
                completed_time_expr_parts.append(col)
        completed_time_expr = f"COALESCE({', '.join(completed_time_expr_parts)})" if completed_time_expr_parts else "'-'"

        rows = conn.execute(
            f'''
            SELECT
                id AS report_id,
                patient_name,
                test_type AS test_name,
                COALESCE(workflow_status, 'Pending') AS status,
                {completed_time_expr} AS completed_time
            FROM lab_test_requests
            WHERE lower(COALESCE(workflow_status, '')) IN ('report ready', 'completed', 'delivered')
              AND date({completed_time_expr}) = date('now','localtime')
            ORDER BY datetime({completed_time_expr}) DESC, id DESC
            LIMIT 300
            '''
        ).fetchall()
        if not rows:
            return _response(True, 'No ready reports for today.')
        return _response(
            True,
            'Ready reports for today.',
            'table',
            table=_table(
                ['report_id', 'patient_name', 'test_name', 'status', 'completed_time'],
                [[r['report_id'], r['patient_name'], r['test_name'], r['status'], r['completed_time']] for r in rows],
            ),
        )

    if intent == 'ASSIGNED_TESTS':
        rows = list_lab_requests(role='Lab', user_id=user_id, filter_key='assigned')
        if not rows:
            return _response(True, 'No tests assigned to you.')
        return _response(
            True,
            'Tests assigned to you.',
            'table',
            table=_table(
                ['test_id', 'patient_name', 'test_name', 'status'],
                [[r.get('id'), r.get('patient_name'), r.get('test_type'), r.get('workflow_status') or r.get('status')] for r in rows],
            ),
        )

    if intent == 'TODAY_TESTS':
        rows = list_lab_requests(role='Lab', user_id=user_id, today_only=True)
        if not rows:
            return _response(True, 'No lab tests found for today.')
        return _response(
            True,
            "Today's lab tests.",
            'table',
            table=_table(
                ['test_id', 'patient_name', 'test_name', 'doctor_name', 'priority', 'status', 'requested_time'],
                [
                    [
                        r.get('id'),
                        r.get('patient_name'),
                        r.get('test_type'),
                        r.get('doctor_name'),
                        r.get('priority'),
                        r.get('workflow_status') or r.get('status'),
                        r.get('requested_date'),
                    ]
                    for r in rows
                ],
            ),
        )

    if intent == 'LAB_PERFORMANCE':
        ltr_cols = _table_columns(conn, 'lab_test_requests')
        has_due_at = 'due_at' in ltr_cols
        has_requested = 'requested_date' in ltr_cols
        has_expected_hours = 'expected_tat_hours' in ltr_cols
        has_delivered = 'delivered_at' in ltr_cols
        has_report_ready = 'report_ready_at' in ltr_cols
        has_updated_at = 'updated_at' in ltr_cols

        expected_expr = None
        if has_due_at:
            expected_expr = 'due_at'
        elif has_requested and has_expected_hours:
            expected_expr = "datetime(requested_date, '+' || COALESCE(expected_tat_hours, 24) || ' hours')"
        elif has_requested:
            expected_expr = "datetime(requested_date, '+24 hours')"

        completed_time_expr = None
        if has_delivered:
            completed_time_expr = 'delivered_at'
        elif has_report_ready:
            completed_time_expr = 'report_ready_at'
        elif has_updated_at:
            completed_time_expr = 'updated_at'

        total_tests = conn.execute('SELECT COUNT(*) FROM lab_test_requests').fetchone()[0]
        completed_tests = conn.execute(
            "SELECT COUNT(*) FROM lab_test_requests WHERE lower(COALESCE(workflow_status, '')) IN ('completed', 'delivered')"
        ).fetchone()[0]
        pending_tests = conn.execute(
            "SELECT COUNT(*) FROM lab_test_requests WHERE lower(COALESCE(workflow_status, 'pending')) IN ('requested', 'pending', 'sample collected', 'in processing')"
        ).fetchone()[0]
        delayed_tests = 0
        if expected_expr:
            delayed_tests = conn.execute(
                f"""
                SELECT COUNT(*) FROM lab_test_requests
                WHERE lower(COALESCE(workflow_status, 'pending')) NOT IN ('completed', 'delivered')
                  AND {expected_expr} IS NOT NULL
                  AND datetime('now') > datetime({expected_expr})
                """
            ).fetchone()[0]

        avg_tat_hours = 0.0
        if has_requested and completed_time_expr:
            avg_row = conn.execute(
                f"""
                SELECT AVG((julianday({completed_time_expr}) - julianday(requested_date)) * 24.0) AS avg_hours
                FROM lab_test_requests
                WHERE lower(COALESCE(workflow_status, '')) IN ('completed', 'delivered')
                  AND requested_date IS NOT NULL
                  AND {completed_time_expr} IS NOT NULL
                """
            ).fetchone()
            avg_tat_hours = float(avg_row['avg_hours'] or 0.0) if avg_row else 0.0

        rows = [
            ['Total Tests', total_tests],
            ['Completed Tests', completed_tests],
            ['Pending Tests', pending_tests],
            ['Delayed Tests', delayed_tests],
            ['Avg Turnaround Time', f'{avg_tat_hours:.1f} hrs'],
        ]
        return _response(True, 'Lab Performance', 'table', table=_table(['metric', 'value'], rows))

    if intent == 'DELAYED_REPORTS':
        ltr_cols = _table_columns(conn, 'lab_test_requests')
        has_due_at = 'due_at' in ltr_cols
        has_requested = 'requested_date' in ltr_cols
        has_expected_hours = 'expected_tat_hours' in ltr_cols

        expected_expr = None
        if has_due_at:
            expected_expr = 'ltr.due_at'
        elif has_requested and has_expected_hours:
            expected_expr = "datetime(ltr.requested_date, '+' || COALESCE(ltr.expected_tat_hours, 24) || ' hours')"
        elif has_requested:
            expected_expr = "datetime(ltr.requested_date, '+24 hours')"

        if not expected_expr:
            return _response(True, 'No delayed reports.')

        rows = conn.execute(
            f'''
            SELECT
                ltr.id AS request_id,
                ltr.patient_name,
                ltr.test_type AS test_name,
                COALESCE(ltr.workflow_status, 'Pending') AS status,
                {expected_expr} AS expected_time,
                CAST((julianday('now') - julianday({expected_expr})) * 24 * 60 AS INTEGER) AS delay_minutes
            FROM lab_test_requests ltr
            WHERE lower(COALESCE(ltr.workflow_status, 'pending')) NOT IN ('completed', 'delivered')
              AND {expected_expr} IS NOT NULL
              AND datetime('now') > datetime({expected_expr})
            ORDER BY datetime({expected_expr}) ASC, ltr.id DESC
            LIMIT 300
            '''
        ).fetchall()
        if not rows:
            return _response(True, 'No delayed reports.')
        return _response(
            True,
            'Delayed reports.',
            'table',
            table=_table(
                ['request_id', 'patient_name', 'test_name', 'status', 'expected_time', 'delay_minutes'],
                [[r['request_id'], r['patient_name'], r['test_name'], r['status'], r['expected_time'], max(int(r['delay_minutes'] or 0), 0)] for r in rows],
            ),
        )

    if intent in ['PENDING_TESTS', 'VIEW_PENDING_TESTS', 'VIEW_COMPLETED_TESTS', 'SEARCH_TESTS', 'URGENT_LAB_REQUESTS']:
        key = 'pending' if intent in ['PENDING_TESTS', 'VIEW_PENDING_TESTS'] else ('completed' if intent == 'VIEW_COMPLETED_TESTS' else ('urgent' if intent == 'URGENT_LAB_REQUESTS' else 'all'))
        rows = list_lab_requests(role='Lab', user_id=user_id, filter_key=key)
        if intent == 'URGENT_LAB_REQUESTS':
            if not rows:
                return _response(True, 'No urgent lab requests available.')
            return _response(
                True,
                'Urgent lab requests.',
                'table',
                table=_table(
                    ['request_id', 'patient_name', 'test_name', 'status', 'priority'],
                    [[r.get('id'), r.get('patient_name'), r.get('test_type'), r.get('workflow_status') or r.get('status'), r.get('priority')] for r in rows],
                ),
            )
        return _response(True, 'Lab tests.' if rows else 'No lab tests found.', 'table' if rows else 'text', table=_table(['id', 'test_id', 'patient_name', 'doctor_name', 'test_type', 'priority', 'workflow_status', 'result_status', 'requested_date'], [[r.get('id'), r.get('test_id'), r.get('patient_name'), r.get('doctor_name'), r.get('test_type'), r.get('priority'), r.get('workflow_status'), r.get('result_status'), r.get('requested_date')] for r in rows]) if rows else None)

    if intent == 'UPDATE_REPORT':
        payload = _extract_report_update_fields(message)
        report_id = payload.get('report_id')
        result_summary = payload.get('result')
        status = payload.get('status')
        remarks = payload.get('remarks')
        missing = []
        if not report_id:
            missing.append('report_id')
        if not any([result_summary, status, remarks]):
            missing.extend(['result/status/remarks'])
        if missing:
            return _response(
                True,
                'Please provide report ID and details (result/status/remarks).',
                requires_input=True,
                missing_fields=missing,
            )

        row = conn.execute('SELECT id, report_status, result_summary, remarks FROM lab_reports WHERE id = ? LIMIT 1', (int(report_id),)).fetchone()
        if not row:
            return _response(False, f'Report {report_id} not found.')

        updates = []
        params: List[Any] = []
        if result_summary:
            updates.append('result_summary = ?')
            params.append(result_summary)
        if status:
            updates.append('report_status = ?')
            params.append(status)
        if remarks:
            updates.append('remarks = ?')
            params.append(remarks)
        updates.append('uploaded_at = ?')
        params.append(_now())
        params.append(int(report_id))
        conn.execute(f"UPDATE lab_reports SET {', '.join(updates)} WHERE id = ?", params)

        updated = conn.execute(
            '''
            SELECT id AS report_id, COALESCE(result_summary, '-') AS result, COALESCE(report_status, '-') AS status, COALESCE(remarks, '-') AS remarks
            FROM lab_reports
            WHERE id = ?
            LIMIT 1
            ''',
            (int(report_id),),
        ).fetchone()
        return _response(
            True,
            'Report updated successfully.',
            'table',
            table=_table(
                ['report_id', 'result', 'status', 'remarks'],
                [[updated['report_id'], updated['result'], updated['status'], updated['remarks']]],
            ),
            updated_dashboard=True,
        )

    if intent == 'UPDATE_TEST_RESULT':
        parsed = _extract_test_result_update_fields(message)
        test_id = parsed.get('test_id')
        result_value = parsed.get('result')
        missing = []
        if not test_id:
            missing.append('test_id')
        if not result_value:
            missing.append('result')
        if missing:
            return _response(
                True,
                'Please provide test ID and result value. Example: Update test TEST00530 result to Normal.',
                requires_input=True,
                missing_fields=missing,
            )

        row = conn.execute(
            '''
            SELECT id, test_id
            FROM lab_test_requests
            WHERE upper(test_id) = upper(?)
            LIMIT 1
            ''',
            (test_id,),
        ).fetchone()
        if not row:
            return _response(False, f'Test {test_id} not found.')

        conn.execute(
            '''
            UPDATE lab_test_requests
            SET result_status = ?,
                workflow_status = 'Completed',
                processing_status = 'Completed',
                result_entered_at = COALESCE(result_entered_at, ?),
                updated_at = ?
            WHERE id = ?
            ''',
            (result_value, _now(), _now(), row['id']),
        )
        conn.execute(
            '''
            UPDATE lab_reports
            SET result_summary = ?,
                report_status = 'Completed',
                uploaded_at = COALESCE(uploaded_at, ?)
            WHERE lab_test_request_id = ?
            ''',
            (result_value, _now(), row['id']),
        )
        return _response(
            True,
            'Test result updated successfully.',
            'table',
            table=_table(
                ['test_id', 'result', 'status'],
                [[row['test_id'], result_value, 'Completed']],
            ),
            updated_dashboard=True,
        )

    if intent in ['UPDATE_TEST_STATUS', 'UPLOAD_RESULT', 'MARK_REPORT_READY', 'GENERATE_REPORT', 'NOTIFY_USERS']:
        rid = _extract_id(message)
        if not rid:
            test_code = _extract_test_id(message)
            if test_code:
                req = conn.execute('SELECT id FROM lab_test_requests WHERE upper(test_id)=upper(?) LIMIT 1', (test_code,)).fetchone()
                rid = req['id'] if req else None
        if not rid:
            missing_label = 'test_id' if intent in ['UPLOAD_RESULT', 'MARK_REPORT_READY', 'GENERATE_REPORT'] else 'request_id'
            prompt = 'Please provide test_id.' if missing_label == 'test_id' else 'Please provide request ID.'
            return _response(True, prompt, requires_input=True, missing_fields=[missing_label])
        if intent == 'UPDATE_TEST_STATUS':
            target = 'Completed' if 'complete' in low else ('Sample Collected' if 'sample' in low else 'In Processing')
            out = update_lab_request_status(rid, target, updated_by_role='Lab', updated_by_user_id=user_id, note='Updated via chatbot')
            return _response(bool(out.get('success')), out.get('message', 'Status updated.'), 'confirmation' if out.get('success') else 'text', updated_dashboard=bool(out.get('success')))
        if intent == 'UPLOAD_RESULT':
            out = handle_lab_chat_command(f'upload result {rid} normal', role='Lab', user_id=user_id)
            return _response(bool(out.get('success')), out.get('response', 'Result uploaded.'), 'confirmation' if out.get('success') else 'text', updated_dashboard=bool(out.get('success')))
        if intent == 'MARK_REPORT_READY':
            cur = conn.execute('SELECT workflow_status FROM lab_test_requests WHERE id = ? LIMIT 1', (rid,)).fetchone()
            if cur and str(cur['workflow_status'] or '').lower() in {'completed', 'delivered'}:
                return _response(True, f"Test is already in '{cur['workflow_status']}' status.", 'confirmation')
            out = update_lab_request_status(rid, 'Report Ready', updated_by_role='Lab', updated_by_user_id=user_id, note='Marked ready via chatbot')
            return _response(bool(out.get('success')), out.get('message', 'Report ready.'), 'confirmation' if out.get('success') else 'text', updated_dashboard=bool(out.get('success')))
        if intent == 'GENERATE_REPORT':
            cur = conn.execute('SELECT workflow_status FROM lab_test_requests WHERE id = ? LIMIT 1', (rid,)).fetchone()
            if cur and str(cur['workflow_status'] or '').lower() in {'completed', 'delivered'}:
                return _response(True, f"Report is already finalized with status '{cur['workflow_status']}'.", 'confirmation')
            out = handle_lab_chat_command(f'generate report {rid}', role='Lab', user_id=user_id)
            return _response(bool(out.get('success')), out.get('response', 'Report generated.'), 'confirmation' if out.get('success') else 'text', updated_dashboard=bool(out.get('success')))
        conn.execute('INSERT INTO notifications(audience_role,category,title,message,is_read,created_at,notification_type,priority) VALUES(?,?,?,?,?,?,?,?)', ('Doctor', 'lab', 'Lab update', f'Lab update available for request #{rid}', 0, _now(), 'lab', 'Normal'))
        return _response(True, 'Notifications sent.', 'confirmation', updated_dashboard=True)

    if 'critical' in low:
        rows = get_critical_alerts(today_only=('today' in low))
        return _response(True, 'Critical alerts.' if rows else 'No critical alerts.', 'table' if rows else 'text', table=_table(['severity', 'title', 'message', 'created_at'], [[r.get('severity'), r.get('title'), r.get('message'), r.get('created_at')] for r in rows]) if rows else None)

    return _response(True, 'Try: update test TEST00530 result to Normal, pending tests, upload result <id>, mark report ready <id>, generate report <id>.')


def _handle_patient_flow(conn, user_id: int, message: str, intent: str):
    low = message.lower()
    if intent == 'QUEUE_STATUS':
        rows = [dict(r, is_active=1) for r in get_department_queue(None)]
        return _response(True, 'Queue status.' if rows else 'Queue empty.', 'table' if rows else 'text', table=_table(['token', 'department', 'queue_number', 'estimated_wait_minutes', 'active'], [[r.get('token'), r.get('department'), r.get('queue_number'), r.get('estimated_wait_minutes'), r.get('is_active')] for r in rows]) if rows else None)
    if intent == 'BED_AVAILABILITY':
        rows = [dict(r) for r in get_all_beds()]
        return _response(True, 'Bed availability.' if rows else 'No bed data.', 'table' if rows else 'text', table=_table(['bed_id', 'ward', 'bed_number', 'status', 'patient_name'], [[r.get('id'), r.get('ward_name'), r.get('bed_number'), r.get('status'), r.get('patient_name') or '-'] for r in rows]) if rows else None)
    if intent == 'MOVE_PATIENT':
        t = re.search(r'token\s*([A-Za-z0-9\-]+)', message, re.IGNORECASE)
        stage = 'In consultation' if 'consult' in low else ('Sent to lab' if 'lab' in low else ('Completed / exited' if 'complete' in low else ('Waiting' if 'check' in low else None)))
        if not t or not stage:
            return _response(True, 'Provide token and stage (checked/consult/lab/completed).', requires_input=True, missing_fields=['token', 'target_stage'])
        out = transition_patient_stage(t.group(1), stage, actor_user_id=user_id, actor_role='Administrator', action_source='chatbot', notes='Moved via chatbot')
        return _response(bool(out.get('success')), out.get('message', 'Patient moved.'), 'confirmation' if out.get('success') else 'text', updated_dashboard=bool(out.get('success')))
    if intent == 'FLOW_ALERTS' or 'alert' in low:
        rows = [dict(r) for r in get_flow_alerts(unread_only=False, limit=25)]
        return _response(True, 'Flow alerts.' if rows else 'No flow alerts.', 'table' if rows else 'text', table=_table(['severity', 'title', 'message', 'department', 'created_at'], [[r.get('severity'), r.get('title'), r.get('message'), r.get('department'), r.get('created_at')] for r in rows]) if rows else None)
    out = handle_patient_flow_chat_command(message, user_role='Administrator', user_id=user_id)
    if out.get('data') and isinstance(out['data'], list) and len(out['data']) > 0:
        cols = list(out['data'][0].keys())
        if len(cols) >= 2:
            return _response(bool(out.get('success', True)), out.get('response', 'Processed.'), 'table', table=_table(cols, [[x.get(c, '') for c in cols] for x in out['data']]))
    return _response(bool(out.get('success', True)), out.get('response', 'Processed.'))


def _handle_diagnostic(conn, user_id: int, message: str, intent: str):
    account=conn.execute('SELECT role FROM users WHERE id=? AND is_active=1',(user_id,)).fetchone()
    if not account or account['role'] not in ('Administrator','Doctor','Patient','Lab'):
        return _response(False,'Access denied.')
    role=account['role']
    if intent in ('RESULT_TRENDS','PATIENT_DIAGNOSTIC_HISTORY'):
        pid=_extract_id(message)
        if role=='Patient' and pid and not conn.execute('SELECT 1 FROM patients WHERE id=? AND user_id=?',(pid,user_id)).fetchone():
            return _response(False,'Access denied.')
        if role=='Doctor' and pid and not conn.execute('SELECT 1 FROM patients p JOIN doctors d ON d.id=p.assigned_doctor_id WHERE p.id=? AND d.user_id=?',(pid,user_id)).fetchone():
            return _response(False,'Access denied.')
    slot_or_package = None if role=='Patient' else _handle_lab_slot_and_package_intents(conn, user_id, message, intent, actor_role=role)
    if slot_or_package is not None:
        return slot_or_package
    if intent in ['DIAGNOSTIC_SUMMARY', 'GREETING']:
        stats = get_diagnostic_stats(role=role, user_id=user_id)
        return _response(True, 'Diagnostic summary.', 'table', table=_table(['metric', 'value'], [[k, v] for k, v in stats.items()]))
    if intent == 'CRITICAL_ALERTS':
        rows = get_critical_results(role=role, user_id=user_id)
        return _response(True, 'Critical alerts.' if rows else 'No critical alerts.', 'table' if rows else 'text', table=_table(['test_id', 'patient_name', 'test_type', 'flags', 'status', 'workflow_status'], [[r.get('test_id'), r.get('patient_name'), r.get('test_type'), r.get('flags'), r.get('status'), r.get('workflow_status')] for r in rows]) if rows else None)
    if intent == 'RESULT_TRENDS':
        pid = _extract_id(message)
        if not pid:
            return _response(True, 'Please provide patient ID for trends.', requires_input=True, missing_fields=['patient_id'])
        rows = get_result_trends(pid)
        return _response(True, 'Result trends.' if rows else 'No trend data.', 'table' if rows else 'text', table=_table(['requested_date', 'parameter_name', 'parameter_value', 'normal_range'], [[r.get('requested_date'), r.get('parameter_name'), r.get('parameter_value'), r.get('normal_range')] for r in rows]) if rows else None)
    if intent == 'PATIENT_DIAGNOSTIC_HISTORY':
        pid = _extract_id(message)
        if not pid and role == 'Patient':
            p = conn.execute('SELECT id FROM patients WHERE user_id = ?', (user_id,)).fetchone()
            pid = p['id'] if p else None
        if not pid:
            return _response(True, 'Please provide patient ID for diagnostic history.', requires_input=True, missing_fields=['patient_id'])
        rows = conn.execute('SELECT test_id, test_type, requested_date, workflow_status, result_status, ai_summary, follow_up_recommendation FROM lab_test_requests WHERE patient_id = ? ORDER BY id DESC LIMIT 30', (pid,)).fetchall()
        return _response(True, 'Patient diagnostic history.' if rows else 'No diagnostic history found.', 'table' if rows else 'text', table=_table(['test_id', 'test_type', 'requested_date', 'workflow_status', 'result_status', 'summary', 'follow_up'], [[r['test_id'], r['test_type'], r['requested_date'], r['workflow_status'], r['result_status'], r['ai_summary'] or '-', r['follow_up_recommendation'] or '-'] for r in rows]) if rows else None)
    rows = get_all_lab_tests(role=role, user_id=user_id)
    return _response(True, 'Diagnostic list.' if rows else 'No diagnostics found.', 'table' if rows else 'text', table=_table(['test_id', 'patient_name', 'test_type', 'workflow_status', 'result_status', 'priority'], [[r.get('test_id'), r.get('patient_name'), r.get('test_type'), r.get('workflow_status'), r.get('result_status'), r.get('priority')] for r in rows]) if rows else None)


def process_chatbot_message(role: str, user_id: int, message: str, forced_role: Optional[str] = None) -> Dict[str, Any]:
    text = (message or '').strip()
    if not text:
        return _response(False, 'Please enter a message.')
    r = _normalize_role(forced_role or role)
    conn = get_db_connection()
    try:
        intent = _detect_intent(r, text)
        if r == 'patient':
            out = _handle_patient(conn, user_id, text, intent)
        elif r == 'doctor':
            out = _handle_doctor(conn, user_id, text, intent)
        elif r == 'admin':
            out = _handle_admin(conn, user_id, text, intent)
        elif r == 'lab':
            out = _handle_lab(conn, user_id, text, intent)
        elif r == 'patient_flow':
            out = _handle_patient_flow(conn, user_id, text, intent)
        elif r == 'diagnostic':
            out = _handle_diagnostic(conn, user_id, text, intent)
        else:
            out = _response(False, 'Role is not supported for chatbot access.')

        # Auto-audit every chatbot action across roles.
        if intent != 'UNKNOWN':
            role_name = {
                'patient': 'Patient',
                'doctor': 'Doctor',
                'admin': 'Admin',
                'lab': 'Lab Assistant',
                'patient_flow': 'Admin',
                'diagnostic': 'Lab Assistant',
            }.get(r, 'System')
            action_overrides = {
                'BOOK_APPOINTMENT': 'Booked Appointment',
                'CANCEL_APPOINTMENT': 'Cancelled Appointment',
                'VIEW_REPORTS': 'Viewed Report',
                'VIEW_PRESCRIPTIONS': 'Viewed Prescription',
                'SEARCH_PATIENT': 'Viewed Patient Details',
                'VIEW_PATIENT_DETAILS': 'Viewed Patient Details',
                'ADD_PRESCRIPTION': 'Wrote Prescription',
                'REQUEST_LAB': 'Requested Lab Test',
                'VIEW_LAB_STATUS': 'Viewed Lab Result',
                'UPDATE_TEST_STATUS': 'Updated Test Status',
                'UPDATE_TEST_RESULT': 'Updated Test Result',
                'UPDATE_REPORT': 'Updated Patient Report',
                'UPLOAD_RESULT': 'Uploaded Lab Report',
                'GENERATE_REPORT': 'Generated PDF Report',
                'MARK_REPORT_READY': 'Marked Report Completed',
                'VIEW_PENDING_TESTS': 'Viewed Lab Queue',
                'VIEW_COMPLETED_TESTS': 'Viewed Lab Queue',
            }
            module = {
                'patient': 'patient_chatbot',
                'doctor': 'doctor_chatbot',
                'admin': 'admin_chatbot',
                'lab': 'Lab',
                'patient_flow': 'patient_flow_chatbot',
                'diagnostic': 'Lab',
            }.get(r, 'chatbot')
            action_name = action_overrides.get(intent, intent.replace('_', ' ').title())
            if not str(action_name).upper().startswith('TEST_'):
                skip_auto = {'ORDER_ITEM', 'PLACE_ORDER', 'ADD_USER', 'ADD_BED', 'REMOVE_BED', 'ADD_DOCTOR', 'DELETE_DOCTOR'}
                if intent not in skip_auto:
                    log_audit_event(
                        user_id=user_id,
                        role=role_name,
                        action=action_name,
                        module=module,
                        description=f'chatbot_query="{text[:180]}"',
                        conn=conn,
                    )
        conn.commit()
        return out
    except Exception as exc:
        conn.rollback()
        logger.exception('process_chatbot_message failed role=%s user_id=%s', r, user_id)
        return _response(False, 'Unable to process request right now. Please try again.')
    finally:
        conn.close()

