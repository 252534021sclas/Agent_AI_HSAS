from datetime import datetime
import logging

from database.db_setup import get_db_connection

logger = logging.getLogger(__name__)


def _ensure_notifications_table(conn):
    conn.execute(
        '''
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER,
            doctor_id INTEGER,
            user_id INTEGER,
            audience_role TEXT NOT NULL DEFAULT 'Patient',
            family_member_id INTEGER,
            category TEXT NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            is_read INTEGER NOT NULL DEFAULT 0,
            related_lab_test_request_id INTEGER,
            related_report_id INTEGER,
            created_at TEXT NOT NULL
        )
        '''
    )


def create_notification_record(
    *,
    category,
    title,
    message,
    patient_id=None,
    doctor_id=None,
    user_id=None,
    audience_role='Patient',
    family_member_id=None,
    related_lab_test_request_id=None,
    related_report_id=None,
):
    conn = get_db_connection()
    conn.execute(
        '''
        INSERT INTO notifications(
            patient_id, doctor_id, user_id, audience_role, family_member_id,
            category, title, message, is_read, created_at,
            related_lab_test_request_id, related_report_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
        ''',
        (
            patient_id,
            doctor_id,
            user_id,
            audience_role,
            family_member_id,
            category,
            title,
            message,
            datetime.now().isoformat(sep=' '),
            related_lab_test_request_id,
            related_report_id,
        ),
    )
    conn.commit()
    conn.close()


def get_role_notifications(role, user_id=None, limit=100, unread_only=False):
    conn = get_db_connection()
    try:
        _ensure_notifications_table(conn)
        role = (role or '').strip()
        where_clauses = ['audience_role = ?']
        params = [role]

        if user_id is not None:
            where_clauses.append('user_id = ?')
            params.append(user_id)

        if unread_only:
            where_clauses.append('is_read = 0')

        where = ' AND '.join(where_clauses)
        rows = conn.execute(
            f'''
            SELECT id, audience_role AS role, category, title, message, is_read, created_at,
                   related_lab_test_request_id, related_report_id
            FROM notifications
            WHERE {where}
            ORDER BY datetime(created_at) DESC, id DESC
            LIMIT ?
            ''',
            [*params, limit],
        ).fetchall()
        unread = conn.execute(
            f'SELECT COUNT(*) FROM notifications WHERE {" AND ".join([*where_clauses, "is_read = 0"])}',
            params,
        ).fetchone()[0]
        return [dict(r) for r in rows], unread
    except Exception:
        logger.exception('Failed to fetch role notifications for role=%s user_id=%s', role, user_id)
        return [], 0
    finally:
        conn.close()


def mark_role_notification_read(role, user_id, notification_id):
    conn = get_db_connection()
    conn.execute(
        '''
        UPDATE notifications
        SET is_read = 1
        WHERE id = ? AND audience_role = ? AND user_id = ?
        ''',
        (notification_id, role, user_id),
    )
    conn.commit()
    conn.close()


def mark_all_role_notifications_read(role, user_id):
    conn = get_db_connection()
    conn.execute(
        'UPDATE notifications SET is_read = 1 WHERE audience_role = ? AND user_id = ?',
        (role, user_id),
    )
    conn.commit()
    conn.close()


def create_lab_ready_notifications(
    *,
    patient_id,
    patient_user_id,
    patient_name,
    doctor_id,
    doctor_user_id,
    doctor_name,
    report_title,
    lab_test_request_id,
    report_id,
):
    create_notification_record(
        category='report',
        title='Lab report ready',
        message=f'Your {report_title} report is ready.',
        patient_id=patient_id,
        user_id=patient_user_id,
        audience_role='Patient',
        related_lab_test_request_id=lab_test_request_id,
        related_report_id=report_id,
    )
    if doctor_user_id:
        create_notification_record(
            category='report',
            title='Patient report ready',
            message=f"Patient {patient_name}'s {report_title} report is ready for review.",
            patient_id=patient_id,
            doctor_id=doctor_id,
            user_id=doctor_user_id,
            audience_role='Doctor',
            related_lab_test_request_id=lab_test_request_id,
            related_report_id=report_id,
        )

    conn = get_db_connection()
    admin_users = conn.execute(
        "SELECT id FROM users WHERE role = 'Administrator'"
    ).fetchall()
    conn.close()
    for row in admin_users:
        create_notification_record(
            category='report',
            title='Lab report ready',
            message=f"Patient {patient_name}'s {report_title} report is ready.",
            patient_id=patient_id,
            doctor_id=doctor_id,
            user_id=row['id'],
            audience_role='Administrator',
            related_lab_test_request_id=lab_test_request_id,
            related_report_id=report_id,
        )
