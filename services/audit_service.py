from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from database.db_setup import get_db_connection


def _now() -> str:
    return datetime.now().isoformat(sep=' ', timespec='seconds')


def _normalize_role(role: Optional[str]) -> str:
    raw = (role or '').strip().lower()
    if raw in {'administrator', 'admin'}:
        return 'Admin'
    if raw in {'lab', 'lab assistant', 'lab_assistant'}:
        return 'Lab Assistant'
    if raw == 'doctor':
        return 'Doctor'
    if raw == 'patient':
        return 'Patient'
    if not raw:
        return 'System'
    return role.strip().title()


def ensure_audit_table(conn) -> None:
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS audit_logs (
            log_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            user_name TEXT,
            role TEXT,
            action TEXT NOT NULL,
            module TEXT,
            description TEXT,
            timestamp TEXT NOT NULL
        )
        '''
    )
    cols = [r[1] for r in conn.execute("PRAGMA table_info('audit_logs')").fetchall()]

    # Legacy migration: old schema used id/action/user/timestamp only.
    if cols and 'log_id' not in cols and 'id' in cols:
        conn.execute(
            '''
            CREATE TABLE IF NOT EXISTS audit_logs_new (
                log_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                user_name TEXT,
                role TEXT,
                action TEXT NOT NULL,
                module TEXT,
                description TEXT,
                timestamp TEXT NOT NULL
            )
            '''
        )
        action_expr = 'action' if 'action' in cols else "'Unknown Action'"
        user_expr = '"user"' if 'user' in cols else "'System'"
        ts_expr = 'timestamp' if 'timestamp' in cols else ("created_at" if 'created_at' in cols else f"'{_now()}'")
        conn.execute(
            f'''
            INSERT INTO audit_logs_new(log_id, user_id, user_name, role, action, module, description, timestamp)
            SELECT
                id,
                NULL,
                COALESCE({user_expr}, 'System'),
                'System',
                COALESCE({action_expr}, 'Unknown Action'),
                'system',
                '',
                COALESCE({ts_expr}, '{_now()}')
            FROM audit_logs
            '''
        )
        conn.execute('DROP TABLE audit_logs')
        conn.execute('ALTER TABLE audit_logs_new RENAME TO audit_logs')
        cols = [r[1] for r in conn.execute("PRAGMA table_info('audit_logs')").fetchall()]

    required = {
        'user_id': 'INTEGER',
        'user_name': 'TEXT',
        'role': 'TEXT',
        'module': 'TEXT',
        'description': 'TEXT',
        'timestamp': 'TEXT',
        'action': 'TEXT',
    }
    for name, ctype in required.items():
        if name not in cols:
            conn.execute(f'ALTER TABLE audit_logs ADD COLUMN {name} {ctype}')

    # Normalize stale placeholder names from legacy seed data.
    conn.execute(
        '''
        UPDATE audit_logs
        SET user_name = (
            SELECT COALESCE(u.full_name, u.username, audit_logs.user_name)
            FROM users u
            WHERE u.id = audit_logs.user_id
        )
        WHERE lower(COALESCE(user_name, '')) = 'dr. default doctor'
          AND user_id IS NOT NULL
        '''
    )
    conn.execute(
        "DELETE FROM audit_logs WHERE lower(COALESCE(user_name, '')) = 'dr. default doctor'"
    )

    conn.execute('CREATE INDEX IF NOT EXISTS idx_audit_logs_timestamp ON audit_logs(timestamp DESC)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_audit_logs_role_timestamp ON audit_logs(role, timestamp DESC)')


def log_audit_event(
    user_id: Optional[int],
    role: Optional[str],
    action: str,
    module: Optional[str] = None,
    description: Optional[str] = None,
    user_name: Optional[str] = None,
    timestamp: Optional[str] = None,
    conn=None,
) -> None:
    if not action:
        return
    if str(action).strip().upper().startswith('TEST_'):
        return

    own_conn = conn is None
    if own_conn:
        conn = get_db_connection()
    ensure_audit_table(conn)

    role_value = _normalize_role(role)
    user_value = (user_name or '').strip()
    resolved_user = None
    if user_id:
        resolved_user = conn.execute('SELECT full_name, username, role FROM users WHERE id = ?', (user_id,)).fetchone()
        if not resolved_user:
            # Do not log with placeholder user names.
            if own_conn:
                conn.close()
            return
    if resolved_user:
        user_value = user_value or (resolved_user['full_name'] or resolved_user['username'] or '')
        if not role or role_value == 'System':
            role_value = _normalize_role(resolved_user['role'])
    if not user_value:
        # Skip if user cannot be resolved; avoid default placeholders.
        if own_conn:
            conn.close()
        return
    if user_value.strip().lower() == 'dr. default doctor':
        # Never persist placeholder doctor identity.
        if own_conn:
            conn.close()
        return

    conn.execute(
        '''
        INSERT INTO audit_logs(user_id, user_name, role, action, module, description, timestamp)
        VALUES(?,?,?,?,?,?,?)
        ''',
        (
            user_id,
            user_value,
            role_value,
            action.strip(),
            (module or 'general').strip(),
            (description or '').strip(),
            timestamp or _now(),
        ),
    )
    if own_conn:
        conn.commit()
        conn.close()


def fetch_audit_logs(
    role_filter: Optional[str] = None,
    today_only: bool = False,
    user_filter: Optional[str] = None,
    module_filter: Optional[str] = None,
    limit: int = 300,
    conn=None,
) -> List[Dict[str, Any]]:
    own_conn = conn is None
    if own_conn:
        conn = get_db_connection()
    ensure_audit_table(conn)

    where = [
        "upper(COALESCE(action,'')) NOT LIKE 'TEST_%'",
        "upper(COALESCE(description,'')) NOT LIKE '%TEST_AUDIT%'",
        "lower(COALESCE(action,'')) NOT LIKE 'get /api/%'",
        "lower(COALESCE(action,'')) NOT LIKE 'post /api/%'",
        "lower(COALESCE(action,'')) NOT LIKE 'put /api/%'",
        "lower(COALESCE(action,'')) NOT LIKE 'patch /api/%'",
        "lower(COALESCE(action,'')) NOT LIKE 'delete /api/%'",
        "lower(COALESCE(module,'')) NOT IN ('internal', 'system', 'system_internal')",
    ]
    params: List[Any] = []
    if role_filter:
        where.append('lower(COALESCE(role, "")) = lower(?)')
        params.append(_normalize_role(role_filter))
    if today_only:
        where.append("date(timestamp) = date('now','localtime')")
    if user_filter:
        where.append('lower(COALESCE(user_name, "")) LIKE ?')
        params.append(f'%{user_filter.strip().lower()}%')
    if module_filter:
        where.append('lower(COALESCE(module, "")) LIKE ?')
        params.append(f'%{module_filter.strip().lower()}%')

    rows = conn.execute(
        f'''
        SELECT
            log_id,
            user_id,
            COALESCE(user_name, 'Unknown User') AS user_name,
            COALESCE(role, 'System') AS role,
            COALESCE(action, '-') AS action,
            COALESCE(module, '-') AS module,
            COALESCE(description, '') AS description,
            COALESCE(timestamp, '') AS timestamp
        FROM audit_logs
        WHERE {' AND '.join(where)}
        ORDER BY datetime(timestamp) DESC, log_id DESC
        LIMIT ?
        ''',
        params + [max(1, int(limit or 300))],
    ).fetchall()

    result = [dict(r) for r in rows]
    if own_conn:
        conn.commit()
        conn.close()
    return result
