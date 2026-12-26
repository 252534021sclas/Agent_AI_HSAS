import json
from datetime import datetime

from database.db_setup import get_db_connection


def save_chat_message(patient_id, role, message, message_type='text', ui_payload=None, session_id=None):
    conn = get_db_connection()
    conn.execute(
        '''
        INSERT INTO chat_history(patient_id, role, message, message_type, metadata_json, session_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ''',
        (
            patient_id,
            role,
            message or '',
            message_type or 'text',
            json.dumps(ui_payload) if ui_payload is not None else None,
            session_id,
            datetime.now().isoformat(sep=' '),
        ),
    )
    conn.commit()
    conn.close()


def get_chat_history(patient_id, limit=80):
    conn = get_db_connection()
    rows = conn.execute(
        '''
        SELECT id, role, message, message_type, metadata_json, session_id, created_at
        FROM chat_history
        WHERE patient_id = ?
        ORDER BY created_at DESC, id DESC
        LIMIT ?
        ''',
        (patient_id, max(1, min(limit, 500))),
    ).fetchall()
    conn.close()
    data = []
    for row in reversed(rows):
        item = dict(row)
        if item.get('metadata_json'):
            try:
                item['ui_payload'] = json.loads(item['metadata_json'])
            except (json.JSONDecodeError, TypeError):
                item['ui_payload'] = None
        else:
            item['ui_payload'] = None
        data.append(item)
    return data


def save_role_chat_message(user_id, role, speaker, message, message_type='text', ui_payload=None, session_id=None):
    import re
    if speaker=='user' and re.search(r'(?i)\b(pass|password)\b',message or ''):
        message='[Credential message omitted]'
        ui_payload=None
    conn = get_db_connection()
    conn.execute(
        '''
        INSERT INTO role_chat_history(user_id, role, speaker, message, message_type, metadata_json, session_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        (
            user_id,
            role,
            speaker,
            message or '',
            message_type or 'text',
            json.dumps(ui_payload) if ui_payload is not None else None,
            session_id,
            datetime.now().isoformat(sep=' '),
        ),
    )
    conn.commit()
    conn.close()


def get_role_chat_history(user_id, role, limit=120):
    conn = get_db_connection()
    rows = conn.execute(
        '''
        SELECT id, speaker, message, message_type, metadata_json, session_id, created_at
        FROM role_chat_history
        WHERE user_id = ? AND role = ?
        ORDER BY created_at DESC, id DESC
        LIMIT ?
        ''',
        (user_id, role, max(1, min(limit, 500))),
    ).fetchall()
    conn.close()
    data = []
    for row in reversed(rows):
        item = dict(row)
        if item.get('metadata_json'):
            try:
                item['ui_payload'] = json.loads(item['metadata_json'])
            except (json.JSONDecodeError, TypeError):
                item['ui_payload'] = None
        else:
            item['ui_payload'] = None
        data.append(item)
    return data
