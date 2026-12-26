import os
import random
import shutil
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta

DB_PATH = os.path.join(os.path.dirname(__file__), 'hospital_realistic.db')
SCHEMA_VERSION = '2026.04.realistic-hospital-v5-lab-role-full'


def ensure_patient_flow_schema(conn):
    conn.executescript(
        '''
        CREATE TABLE IF NOT EXISTS patient_flow_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT UNIQUE NOT NULL,
            patient_id INTEGER,
            patient_name TEXT NOT NULL,
            age INTEGER,
            gender TEXT,
            symptoms TEXT,
            department TEXT NOT NULL,
            priority_level TEXT NOT NULL DEFAULT 'Normal',
            entry_type TEXT NOT NULL,
            appointment_id INTEGER,
            doctor_id INTEGER,
            current_status TEXT NOT NULL DEFAULT 'Registered',
            current_location TEXT NOT NULL DEFAULT 'reception',
            queue_number INTEGER,
            emergency_flag INTEGER NOT NULL DEFAULT 0,
            escalation_reason TEXT,
            escalation_time TEXT,
            waiting_since TEXT,
            arrival_time TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS patient_flow_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_flow_entry_id INTEGER NOT NULL,
            token TEXT NOT NULL,
            department TEXT NOT NULL,
            queue_type TEXT NOT NULL DEFAULT 'normal',
            queue_number INTEGER NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            called_at TEXT,
            completed_at TEXT,
            estimated_wait_minutes INTEGER,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS patient_flow_transitions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_flow_entry_id INTEGER NOT NULL,
            token TEXT NOT NULL,
            from_stage TEXT,
            to_stage TEXT NOT NULL,
            from_location TEXT,
            to_location TEXT NOT NULL,
            updated_by_user_id INTEGER,
            updated_by_role TEXT,
            action_source TEXT NOT NULL DEFAULT 'dashboard',
            notes TEXT,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS flow_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_type TEXT NOT NULL,
            severity TEXT NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            department TEXT,
            token TEXT,
            patient_flow_entry_id INTEGER,
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS bed_allocations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_flow_entry_id INTEGER NOT NULL,
            token TEXT NOT NULL,
            bed_id INTEGER NOT NULL,
            ward_name TEXT NOT NULL,
            allocated_at TEXT NOT NULL,
            released_at TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            notes TEXT
        );

        CREATE INDEX IF NOT EXISTS idx_pf_entries_status
            ON patient_flow_entries(current_status, department, priority_level);
        CREATE INDEX IF NOT EXISTS idx_pf_queue_dept_active
            ON patient_flow_queue(department, is_active, queue_number);
        CREATE INDEX IF NOT EXISTS idx_pf_transitions_token
            ON patient_flow_transitions(token, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_pf_alerts_unread
            ON flow_alerts(is_read, severity, created_at DESC);
        '''
    )


def ensure_future_doctor_slots(conn, days=7):
    cursor = conn.cursor()
    now = datetime.now()
    slot_times = ['10:00', '11:30', '14:00', '16:00']
    doctors = cursor.execute(
        '''
        SELECT id, shift_start, shift_end
        FROM doctors
        WHERE lower(coalesce(availability_status, 'available')) IN ('available', 'active')
        '''
    ).fetchall()
    for doctor in doctors:
        doctor_id = int(doctor['id'])
        has_future = cursor.execute(
            '''
            SELECT 1
            FROM doctor_slots
            WHERE doctor_id = ?
              AND slot_date >= ?
              AND lower(coalesce(slot_status, 'available')) = 'available'
            LIMIT 1
            ''',
            (doctor_id, now.date().isoformat()),
        ).fetchone()
        if has_future:
            continue
        try:
            shift_start = datetime.strptime(str(doctor['shift_start'] or '09:00')[:5], '%H:%M').time()
            shift_end = datetime.strptime(str(doctor['shift_end'] or '17:00')[:5], '%H:%M').time()
        except ValueError:
            shift_start = datetime.strptime('09:00', '%H:%M').time()
            shift_end = datetime.strptime('17:00', '%H:%M').time()
        for day in range(1, days + 1):
            slot_date = (now.date() + timedelta(days=day)).isoformat()
            for slot_time in slot_times:
                slot_clock = datetime.strptime(slot_time, '%H:%M').time()
                if not (shift_start <= slot_clock < shift_end):
                    continue
                cursor.execute(
                    '''
                    INSERT OR IGNORE INTO doctor_slots(doctor_id, slot_date, slot_time, slot_status, created_at, updated_at)
                    VALUES (?, ?, ?, 'Available', ?, ?)
                    ''',
                    (doctor_id, slot_date, slot_time, now.isoformat(sep=' '), now.isoformat(sep=' ')),
                )


def ensure_chatbot_standard_schema(conn):
    ensure_patient_flow_schema(conn)
    cursor = conn.cursor()
    cursor.executescript(
        '''
        CREATE TABLE IF NOT EXISTS doctor_slots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doctor_id INTEGER NOT NULL,
            slot_date TEXT NOT NULL,
            slot_time TEXT NOT NULL,
            slot_status TEXT NOT NULL DEFAULT 'Available',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(doctor_id, slot_date, slot_time),
            FOREIGN KEY (doctor_id) REFERENCES doctors(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS queues (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT,
            patient_id INTEGER,
            department TEXT,
            queue_number INTEGER,
            status TEXT DEFAULT 'Waiting',
            created_at TEXT,
            updated_at TEXT
        );

        CREATE TABLE IF NOT EXISTS patient_movements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER,
            token TEXT,
            from_stage TEXT,
            to_stage TEXT,
            moved_at TEXT,
            notes TEXT
        );

        CREATE TABLE IF NOT EXISTS diagnostic_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER NOT NULL,
            doctor_id INTEGER,
            test_request_id INTEGER,
            summary TEXT,
            critical_flag INTEGER DEFAULT 0,
            follow_up TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS chatbot_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            role TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            context_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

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
        );
        '''
    )

    # Compatibility view for existing code expecting 'inventory' table.
    cursor.execute('DROP VIEW IF EXISTS inventory')
    cursor.execute(
        '''
        CREATE VIEW IF NOT EXISTS inventory AS
        SELECT
            id,
            item_id,
            item_name,
            item_type,
            quantity AS stock_level,
            unit,
            min_stock_level AS reorder_level,
            availability_status AS status,
            expiry_date,
            last_updated
        FROM inventory_items
        '''
    )

    # Mirror current queue/movement data into compatibility tables.
    now = datetime.now().isoformat(sep=' ')
    cursor.execute(
        '''
        INSERT INTO queues(token, patient_id, department, queue_number, status, created_at, updated_at)
        SELECT pfe.token, pfe.patient_id, pfe.department, pfe.queue_number,
               CASE WHEN pfe.current_status IS NULL OR pfe.current_status = '' THEN 'Waiting' ELSE pfe.current_status END,
               COALESCE(pfe.created_at, ?), COALESCE(pfe.updated_at, ?)
        FROM patient_flow_entries pfe
        WHERE NOT EXISTS (
            SELECT 1 FROM queues q
            WHERE q.token = pfe.token
        )
        ''',
        (now, now),
    )
    cursor.execute(
        '''
        INSERT INTO patient_movements(patient_id, token, from_stage, to_stage, moved_at, notes)
        SELECT e.patient_id, t.token, t.from_stage, t.to_stage, t.created_at, t.notes
        FROM patient_flow_transitions t
        LEFT JOIN patient_flow_entries e ON e.id = t.patient_flow_entry_id
        WHERE NOT EXISTS (
            SELECT 1 FROM patient_movements pm
            WHERE pm.token = t.token
              AND COALESCE(pm.from_stage, '') = COALESCE(t.from_stage, '')
              AND COALESCE(pm.to_stage, '') = COALESCE(t.to_stage, '')
              AND COALESCE(pm.moved_at, '') = COALESCE(t.created_at, '')
        )
        ''',
    )

    cursor.executescript(
        '''
        CREATE TABLE IF NOT EXISTS package_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER NOT NULL,
            package_id INTEGER,
            package_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Requested',
            linked_test_count INTEGER NOT NULL DEFAULT 0,
            requested_by_user_id INTEGER,
            requested_by_role TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE,
            FOREIGN KEY (package_id) REFERENCES lab_packages(id) ON DELETE SET NULL,
            FOREIGN KEY (requested_by_user_id) REFERENCES users(id) ON DELETE SET NULL
        );
        CREATE INDEX IF NOT EXISTS idx_package_requests_patient_created
            ON package_requests(patient_id, created_at DESC);
        '''
    )
    ensure_future_doctor_slots(conn)

    try:
        cursor.execute('ALTER TABLE lab_test_requests ADD COLUMN package_request_id INTEGER')
    except sqlite3.OperationalError:
        pass


def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    from agents.appointment_policy import register
    register(conn)
    conn.execute('PRAGMA busy_timeout=15000')
    conn.execute('PRAGMA foreign_keys = ON')
    conn.execute('PRAGMA journal_mode = WAL')
    return conn


def _current_schema_version():
    if not os.path.exists(DB_PATH):
        return None
    try:
        conn = sqlite3.connect(DB_PATH)
        value = conn.execute(
            "SELECT value FROM app_metadata WHERE key = 'schema_version'"
        ).fetchone()
        conn.close()
        return value[0] if value else None
    except sqlite3.Error:
        return None


def _backup_existing_database():
    if not os.path.exists(DB_PATH):
        return None
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    backup_path = os.path.join(os.path.dirname(DB_PATH), f'hospital_legacy_{timestamp}.db')
    shutil.move(DB_PATH, backup_path)
    return backup_path


def initialize_database(force_reset=False):
    current_version = _current_schema_version()
    if force_reset or (current_version and current_version != SCHEMA_VERSION):
        _backup_existing_database()

    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.executescript(
        '''
        DROP VIEW IF EXISTS inventory;

        CREATE TABLE IF NOT EXISTS app_metadata (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS departments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            department_code TEXT UNIQUE NOT NULL,
            name TEXT UNIQUE NOT NULL,
            floor TEXT,
            extension TEXT,
            description TEXT
        );

        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            role TEXT NOT NULL,
            full_name TEXT NOT NULL,
            contact TEXT,
            last_active TIMESTAMP,
            is_active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS doctors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doctor_id TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            full_name TEXT NOT NULL,
            gender TEXT NOT NULL,
            age INTEGER NOT NULL,
            specialization TEXT NOT NULL,
            qualification TEXT NOT NULL,
            years_of_experience INTEGER NOT NULL,
            phone TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            consultation_fee REAL NOT NULL,
            shift_start TEXT NOT NULL,
            shift_end TEXT NOT NULL,
            availability_status TEXT NOT NULL,
            room_number TEXT UNIQUE NOT NULL,
            department_id INTEGER NOT NULL,
            department TEXT NOT NULL,
            schedule TEXT NOT NULL,
            license_number TEXT UNIQUE,
            user_id INTEGER UNIQUE,
            FOREIGN KEY (department_id) REFERENCES departments(id),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS staff_members (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            staff_code TEXT UNIQUE NOT NULL,
            full_name TEXT NOT NULL,
            role TEXT NOT NULL,
            phone TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            qualification TEXT,
            shift_start TEXT,
            shift_end TEXT,
            department_id INTEGER,
            user_id INTEGER UNIQUE,
            FOREIGN KEY (department_id) REFERENCES departments(id),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS patients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            full_name TEXT NOT NULL,
            age INTEGER NOT NULL,
            gender TEXT NOT NULL,
            blood_group TEXT NOT NULL,
            contact TEXT UNIQUE NOT NULL,
            phone TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            address TEXT NOT NULL,
            city TEXT NOT NULL,
            emergency_contact_name TEXT NOT NULL,
            emergency_contact_phone TEXT NOT NULL,
            date_of_birth TEXT NOT NULL,
            registration_date TEXT NOT NULL,
            symptoms TEXT,
            diagnosis_summary TEXT,
            chronic_conditions TEXT,
            disease_condition TEXT,
            allergies TEXT,
            assigned_doctor_id INTEGER NOT NULL,
            assigned_department_id INTEGER NOT NULL,
            department TEXT NOT NULL,
            status TEXT NOT NULL,
            user_id INTEGER UNIQUE,
            FOREIGN KEY (assigned_doctor_id) REFERENCES doctors(id),
            FOREIGN KEY (assigned_department_id) REFERENCES departments(id),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS appointments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            appointment_id TEXT UNIQUE NOT NULL,
            patient_id INTEGER NOT NULL,
            patient_name TEXT NOT NULL,
            doctor_id INTEGER NOT NULL,
            doctor_name TEXT NOT NULL,
            department_id INTEGER NOT NULL,
            department TEXT NOT NULL,
            appointment_date TEXT NOT NULL,
            appointment_time TEXT NOT NULL,
            token_number INTEGER NOT NULL,
            status TEXT NOT NULL,
            visit_type TEXT NOT NULL,
            reason_for_visit TEXT,
            notes TEXT,
            booking_source TEXT NOT NULL,
            ai_insight TEXT,
            created_at TEXT NOT NULL,
            UNIQUE (doctor_id, appointment_date, appointment_time),
            FOREIGN KEY (patient_id) REFERENCES patients(id),
            FOREIGN KEY (doctor_id) REFERENCES doctors(id),
            FOREIGN KEY (department_id) REFERENCES departments(id)
        );

        CREATE TABLE IF NOT EXISTS beds (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ward_name TEXT NOT NULL,
            bed_number TEXT UNIQUE NOT NULL,
            status TEXT NOT NULL,
            patient_id INTEGER,
            patient_name TEXT,
            admitted_date TEXT,
            estimated_discharge TEXT,
            ai_insight TEXT,
            department_id INTEGER,
            room_type TEXT,
            FOREIGN KEY (patient_id) REFERENCES patients(id),
            FOREIGN KEY (department_id) REFERENCES departments(id)
        );

        CREATE TABLE IF NOT EXISTS labs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lab_code TEXT UNIQUE NOT NULL,
            lab_name TEXT UNIQUE NOT NULL,
            test_category TEXT,
            turnaround_hours INTEGER NOT NULL DEFAULT 24,
            is_active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS lab_staff (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            staff_code TEXT UNIQUE NOT NULL,
            full_name TEXT NOT NULL,
            phone TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            qualification TEXT NOT NULL,
            shift_start TEXT NOT NULL,
            shift_end TEXT NOT NULL,
            lab_id INTEGER,
            user_id INTEGER UNIQUE,
            FOREIGN KEY (lab_id) REFERENCES labs(id),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS lab_test_categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category_name TEXT UNIQUE NOT NULL,
            description TEXT
        );

        CREATE TABLE IF NOT EXISTS lab_tests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            test_code TEXT NOT NULL,
            test_name TEXT NOT NULL,
            category_id INTEGER NOT NULL,
            category TEXT NOT NULL,
            patient_id INTEGER NOT NULL,
            patient_name TEXT NOT NULL,
            doctor_id INTEGER NOT NULL,
            ordered_date TEXT NOT NULL,
            sample_collected_date TEXT,
            report_date TEXT,
            test_date TEXT NOT NULL,
            status TEXT NOT NULL,
            test_type TEXT NOT NULL,
            flags TEXT NOT NULL,
            ai_analysis TEXT,
            confidence INTEGER DEFAULT 0,
            report_content TEXT,
            result_summary TEXT,
            remarks TEXT,
            cost REAL NOT NULL,
            lab_staff_id INTEGER,
            FOREIGN KEY (category_id) REFERENCES lab_test_categories(id),
            FOREIGN KEY (patient_id) REFERENCES patients(id),
            FOREIGN KEY (doctor_id) REFERENCES doctors(id),
            FOREIGN KEY (lab_staff_id) REFERENCES lab_staff(id)
        );

        CREATE TABLE IF NOT EXISTS lab_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_number TEXT UNIQUE NOT NULL,
            lab_test_id INTEGER UNIQUE NOT NULL,
            patient_id INTEGER NOT NULL,
            doctor_id INTEGER NOT NULL,
            ordered_date TEXT NOT NULL,
            sample_collected_date TEXT,
            report_date TEXT,
            status TEXT NOT NULL,
            remarks TEXT,
            FOREIGN KEY (lab_test_id) REFERENCES lab_tests(id) ON DELETE CASCADE,
            FOREIGN KEY (patient_id) REFERENCES patients(id),
            FOREIGN KEY (doctor_id) REFERENCES doctors(id)
        );

        CREATE TABLE IF NOT EXISTS lab_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_number TEXT UNIQUE NOT NULL,
            lab_test_id INTEGER,
            lab_test_request_id INTEGER UNIQUE,
            result_summary TEXT,
            remarks TEXT,
            report_content TEXT,
            test_values TEXT,
            report_file_path TEXT,
            generated_at TEXT,
            generated_by_user_id INTEGER,
            FOREIGN KEY (lab_test_id) REFERENCES lab_tests(id) ON DELETE CASCADE,
            FOREIGN KEY (generated_by_user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS lab_test_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            test_id TEXT UNIQUE NOT NULL,
            legacy_test_id INTEGER,
            patient_id INTEGER NOT NULL,
            patient_name TEXT NOT NULL,
            patient_age INTEGER,
            gender TEXT,
            doctor_id INTEGER NOT NULL,
            doctor_name TEXT,
            department TEXT,
            lab_id INTEGER,
            lab_name TEXT,
            test_type TEXT NOT NULL,
            test_category TEXT,
            priority TEXT NOT NULL DEFAULT 'Normal',
            symptoms_or_reason TEXT,
            requested_date TEXT NOT NULL,
            appointment_id INTEGER,
            requested_by TEXT,
            sample_status TEXT NOT NULL DEFAULT 'Pending',
            processing_status TEXT NOT NULL DEFAULT 'Pending',
            result_status TEXT NOT NULL DEFAULT 'Pending',
            workflow_status TEXT NOT NULL DEFAULT 'Requested',
            requested_by_role TEXT,
            requested_by_user_id INTEGER,
            assigned_lab_staff_id INTEGER,
            updated_by_user_id INTEGER,
            updated_by_role TEXT,
            report_id INTEGER,
            report_file_path TEXT,
            sample_collected_at TEXT,
            processing_started_at TEXT,
            result_entered_at TEXT,
            report_generated_at TEXT,
            report_ready_at TEXT,
            delivered_at TEXT,
            due_at TEXT,
            remarks TEXT,
            correction_allowed INTEGER NOT NULL DEFAULT 1,
            correction_count INTEGER NOT NULL DEFAULT 0,
            is_delayed INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (legacy_test_id) REFERENCES lab_tests(id),
            FOREIGN KEY (patient_id) REFERENCES patients(id),
            FOREIGN KEY (doctor_id) REFERENCES doctors(id),
            FOREIGN KEY (lab_id) REFERENCES labs(id),
            FOREIGN KEY (appointment_id) REFERENCES appointments(id),
            FOREIGN KEY (requested_by_user_id) REFERENCES users(id),
            FOREIGN KEY (assigned_lab_staff_id) REFERENCES lab_staff(id),
            FOREIGN KEY (updated_by_user_id) REFERENCES users(id),
            FOREIGN KEY (report_id) REFERENCES reports(id)
        );

        CREATE TABLE IF NOT EXISTS lab_test_results (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            result_id TEXT UNIQUE NOT NULL,
            test_id INTEGER NOT NULL,
            parameter_name TEXT NOT NULL,
            parameter_value TEXT NOT NULL,
            normal_range TEXT,
            unit TEXT,
            abnormal_flag INTEGER NOT NULL DEFAULT 0,
            comments TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (test_id) REFERENCES lab_test_requests(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS report_files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_id INTEGER NOT NULL,
            test_id INTEGER,
            file_path TEXT NOT NULL,
            storage_provider TEXT DEFAULT 'local',
            created_at TEXT NOT NULL,
            FOREIGN KEY (report_id) REFERENCES reports(id) ON DELETE CASCADE,
            FOREIGN KEY (test_id) REFERENCES lab_test_requests(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS patient_medical_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER NOT NULL,
            related_test_id INTEGER,
            related_report_id INTEGER,
            entry_type TEXT NOT NULL,
            title TEXT NOT NULL,
            details TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE,
            FOREIGN KEY (related_test_id) REFERENCES lab_test_requests(id),
            FOREIGN KEY (related_report_id) REFERENCES reports(id)
        );

        CREATE TABLE IF NOT EXISTS lab_status_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lab_test_request_id INTEGER NOT NULL,
            previous_status TEXT,
            new_status TEXT NOT NULL,
            sample_status TEXT NOT NULL,
            processing_status TEXT NOT NULL,
            result_status TEXT NOT NULL,
            updated_by_user_id INTEGER,
            updated_by_role TEXT,
            note TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (lab_test_request_id) REFERENCES lab_test_requests(id) ON DELETE CASCADE,
            FOREIGN KEY (updated_by_user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS inventory_categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category_name TEXT UNIQUE NOT NULL,
            item_type TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS suppliers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            supplier_code TEXT UNIQUE NOT NULL,
            supplier_name TEXT UNIQUE NOT NULL,
            contact_person TEXT NOT NULL,
            phone TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            address TEXT,
            city TEXT
        );

        CREATE TABLE IF NOT EXISTS inventory_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id TEXT UNIQUE NOT NULL,
            item_code TEXT UNIQUE NOT NULL,
            item_name TEXT NOT NULL,
            item_type TEXT NOT NULL,
            category_id INTEGER NOT NULL,
            supplier_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            unit TEXT NOT NULL,
            batch_number TEXT,
            expiry_date TEXT,
            reorder_level INTEGER NOT NULL,
            min_stock_level INTEGER NOT NULL DEFAULT 25,
            max_stock_level INTEGER NOT NULL DEFAULT 500,
            purchase_price REAL NOT NULL,
            selling_price REAL,
            storage_location TEXT,
            availability_status TEXT NOT NULL,
            ai_prediction TEXT,
            last_updated TEXT NOT NULL,
            FOREIGN KEY (category_id) REFERENCES inventory_categories(id),
            FOREIGN KEY (supplier_id) REFERENCES suppliers(id)
        );
        '''
    )

    # Backward-compatible schema patching for earlier DB files.
    # These columns are required by lab dashboard/service queries.
    for alter_sql in [
        "ALTER TABLE lab_test_requests ADD COLUMN remarks TEXT",
        "ALTER TABLE lab_test_requests ADD COLUMN patient_age INTEGER",
        "ALTER TABLE lab_test_requests ADD COLUMN gender TEXT",
        "ALTER TABLE lab_test_requests ADD COLUMN test_category TEXT",
        "ALTER TABLE lab_test_requests ADD COLUMN result_entered_at TEXT",
        "ALTER TABLE lab_test_requests ADD COLUMN report_generated_at TEXT",
        "ALTER TABLE lab_test_requests ADD COLUMN correction_allowed INTEGER NOT NULL DEFAULT 1",
        "ALTER TABLE lab_test_requests ADD COLUMN correction_count INTEGER NOT NULL DEFAULT 0",
    ]:
        try:
            cursor.execute(alter_sql)
        except sqlite3.OperationalError:
            pass

    cursor.executescript(
        '''
        CREATE TABLE IF NOT EXISTS stock_batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            inventory_item_id INTEGER NOT NULL,
            batch_number TEXT NOT NULL,
            quantity INTEGER NOT NULL,
            expiry_date TEXT,
            received_date TEXT NOT NULL,
            purchase_price REAL NOT NULL,
            UNIQUE (inventory_item_id, batch_number),
            FOREIGN KEY (inventory_item_id) REFERENCES inventory_items(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS purchase_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            purchase_number TEXT UNIQUE NOT NULL,
            inventory_item_id INTEGER NOT NULL,
            supplier_id INTEGER NOT NULL,
            batch_id INTEGER,
            quantity INTEGER NOT NULL,
            purchase_date TEXT NOT NULL,
            purchase_price REAL NOT NULL,
            total_cost REAL NOT NULL,
            FOREIGN KEY (inventory_item_id) REFERENCES inventory_items(id),
            FOREIGN KEY (supplier_id) REFERENCES suppliers(id),
            FOREIGN KEY (batch_id) REFERENCES stock_batches(id)
        );

        CREATE TABLE IF NOT EXISTS stock_issue_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            issue_number TEXT UNIQUE NOT NULL,
            inventory_item_id INTEGER NOT NULL,
            batch_id INTEGER,
            quantity_issued INTEGER NOT NULL,
            issued_to_department_id INTEGER,
            issued_to_ward TEXT,
            issue_date TEXT NOT NULL,
            issued_for TEXT,
            remarks TEXT,
            FOREIGN KEY (inventory_item_id) REFERENCES inventory_items(id),
            FOREIGN KEY (batch_id) REFERENCES stock_batches(id),
            FOREIGN KEY (issued_to_department_id) REFERENCES departments(id)
        );

        CREATE TABLE IF NOT EXISTS low_stock_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            inventory_item_id INTEGER NOT NULL,
            batch_id INTEGER,
            alert_date TEXT NOT NULL,
            current_quantity INTEGER NOT NULL,
            reorder_level INTEGER NOT NULL,
            alert_status TEXT NOT NULL,
            notes TEXT,
            FOREIGN KEY (inventory_item_id) REFERENCES inventory_items(id),
            FOREIGN KEY (batch_id) REFERENCES stock_batches(id)
        );

        CREATE TABLE IF NOT EXISTS inventory_locations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            location_code TEXT UNIQUE NOT NULL,
            location_name TEXT UNIQUE NOT NULL,
            location_type TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS inventory_location_stock (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            inventory_item_id INTEGER NOT NULL,
            location_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            UNIQUE (inventory_item_id, location_id),
            FOREIGN KEY (inventory_item_id) REFERENCES inventory_items(id) ON DELETE CASCADE,
            FOREIGN KEY (location_id) REFERENCES inventory_locations(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS inventory_transfer_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            inventory_item_id INTEGER NOT NULL,
            from_location_id INTEGER NOT NULL,
            to_location_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            transferred_by_user_id INTEGER,
            note TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (inventory_item_id) REFERENCES inventory_items(id) ON DELETE CASCADE,
            FOREIGN KEY (from_location_id) REFERENCES inventory_locations(id),
            FOREIGN KEY (to_location_id) REFERENCES inventory_locations(id),
            FOREIGN KEY (transferred_by_user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS reorder_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            inventory_item_id INTEGER NOT NULL,
            supplier_id INTEGER,
            current_quantity INTEGER NOT NULL,
            suggested_quantity INTEGER NOT NULL,
            threshold_quantity INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending',
            source TEXT NOT NULL DEFAULT 'auto',
            requested_by_user_id INTEGER,
            approved_by_user_id INTEGER,
            note TEXT,
            created_at TEXT NOT NULL,
            approved_at TEXT,
            FOREIGN KEY (inventory_item_id) REFERENCES inventory_items(id) ON DELETE CASCADE,
            FOREIGN KEY (supplier_id) REFERENCES suppliers(id),
            FOREIGN KEY (requested_by_user_id) REFERENCES users(id),
            FOREIGN KEY (approved_by_user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS inventory_usage_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            inventory_item_id INTEGER NOT NULL,
            patient_id INTEGER,
            department_id INTEGER,
            location_id INTEGER,
            quantity INTEGER NOT NULL,
            usage_type TEXT NOT NULL,
            remarks TEXT,
            created_by_user_id INTEGER,
            created_at TEXT NOT NULL,
            FOREIGN KEY (inventory_item_id) REFERENCES inventory_items(id) ON DELETE CASCADE,
            FOREIGN KEY (patient_id) REFERENCES patients(id),
            FOREIGN KEY (department_id) REFERENCES departments(id),
            FOREIGN KEY (location_id) REFERENCES inventory_locations(id),
            FOREIGN KEY (created_by_user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS inventory_audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            inventory_item_id INTEGER,
            action_type TEXT NOT NULL,
            old_value TEXT,
            new_value TEXT,
            actor_user_id INTEGER,
            actor_role TEXT,
            note TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (inventory_item_id) REFERENCES inventory_items(id) ON DELETE SET NULL,
            FOREIGN KEY (actor_user_id) REFERENCES users(id)
        );

        CREATE INDEX IF NOT EXISTS idx_doctors_department_id ON doctors(department_id);
        CREATE INDEX IF NOT EXISTS idx_patients_doctor_id ON patients(assigned_doctor_id);
        CREATE INDEX IF NOT EXISTS idx_patients_department_id ON patients(assigned_department_id);
        CREATE INDEX IF NOT EXISTS idx_appointments_patient_id ON appointments(patient_id);
        CREATE INDEX IF NOT EXISTS idx_appointments_doctor_date ON appointments(doctor_id, appointment_date);
        CREATE INDEX IF NOT EXISTS idx_lab_tests_patient_id ON lab_tests(patient_id);
        CREATE INDEX IF NOT EXISTS idx_lab_tests_doctor_id ON lab_tests(doctor_id);
        CREATE INDEX IF NOT EXISTS idx_inventory_items_status ON inventory_items(availability_status);
        CREATE INDEX IF NOT EXISTS idx_beds_ward_status ON beds(ward_name, status);

        CREATE VIEW IF NOT EXISTS inventory AS
        SELECT
            i.id,
            i.item_name,
            c.category_name AS category,
            i.quantity AS stock_level,
            i.unit,
            s.supplier_name AS supplier,
            i.availability_status AS status,
            i.expiry_date,
            i.last_updated,
            i.ai_prediction
        FROM inventory_items i
        JOIN inventory_categories c ON c.id = i.category_id
        JOIN suppliers s ON s.id = i.supplier_id;
        '''
    )

    cursor.executescript(
        '''
        CREATE TABLE IF NOT EXISTS family_members (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_user_id INTEGER NOT NULL,
            relation TEXT NOT NULL,
            full_name TEXT NOT NULL,
            age INTEGER,
            gender TEXT,
            blood_group TEXT,
            phone TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (patient_user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS symptom_analysis_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER NOT NULL,
            family_member_id INTEGER,
            symptoms_text TEXT NOT NULL,
            severity TEXT NOT NULL,
            suggested_department_id INTEGER,
            suggested_department TEXT,
            suggested_action TEXT,
            emergency_flag INTEGER NOT NULL DEFAULT 0,
            analysis_source TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE,
            FOREIGN KEY (family_member_id) REFERENCES family_members(id) ON DELETE CASCADE,
            FOREIGN KEY (suggested_department_id) REFERENCES departments(id)
        );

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
            created_at TEXT NOT NULL,
            FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE,
            FOREIGN KEY (doctor_id) REFERENCES doctors(id),
            FOREIGN KEY (user_id) REFERENCES users(id),
            FOREIGN KEY (family_member_id) REFERENCES family_members(id) ON DELETE CASCADE,
            FOREIGN KEY (related_lab_test_request_id) REFERENCES lab_test_requests(id),
            FOREIGN KEY (related_report_id) REFERENCES reports(id)
        );

        CREATE TABLE IF NOT EXISTS medical_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER NOT NULL,
            family_member_id INTEGER,
            appointment_id INTEGER,
            doctor_id INTEGER,
            department_id INTEGER,
            record_date TEXT NOT NULL,
            diagnosis TEXT,
            doctor_notes TEXT,
            allergies TEXT,
            treatment_history TEXT,
            report_reference TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE,
            FOREIGN KEY (family_member_id) REFERENCES family_members(id) ON DELETE CASCADE,
            FOREIGN KEY (appointment_id) REFERENCES appointments(id),
            FOREIGN KEY (doctor_id) REFERENCES doctors(id),
            FOREIGN KEY (department_id) REFERENCES departments(id)
        );

        CREATE TABLE IF NOT EXISTS prescriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER NOT NULL,
            family_member_id INTEGER,
            doctor_id INTEGER,
            appointment_id INTEGER,
            medicine_name TEXT NOT NULL,
            dosage TEXT NOT NULL,
            schedule TEXT NOT NULL,
            duration_days INTEGER NOT NULL,
            instructions TEXT,
            refill_required INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL,
            start_date TEXT NOT NULL,
            end_date TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE,
            FOREIGN KEY (family_member_id) REFERENCES family_members(id) ON DELETE CASCADE,
            FOREIGN KEY (doctor_id) REFERENCES doctors(id),
            FOREIGN KEY (appointment_id) REFERENCES appointments(id)
        );

        CREATE TABLE IF NOT EXISTS medication_reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            prescription_id INTEGER NOT NULL,
            reminder_time TEXT NOT NULL,
            reminder_message TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (prescription_id) REFERENCES prescriptions(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS billing_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER NOT NULL,
            family_member_id INTEGER,
            appointment_id INTEGER,
            consultation_charge REAL NOT NULL DEFAULT 0,
            test_charge REAL NOT NULL DEFAULT 0,
            medicine_charge REAL NOT NULL DEFAULT 0,
            total_amount REAL NOT NULL DEFAULT 0,
            paid_amount REAL NOT NULL DEFAULT 0,
            payment_status TEXT NOT NULL,
            invoice_number TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE,
            FOREIGN KEY (family_member_id) REFERENCES family_members(id) ON DELETE CASCADE,
            FOREIGN KEY (appointment_id) REFERENCES appointments(id)
        );

        CREATE TABLE IF NOT EXISTS payment_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            billing_id INTEGER NOT NULL,
            amount REAL NOT NULL,
            payment_method TEXT NOT NULL,
            payment_status TEXT NOT NULL,
            paid_at TEXT NOT NULL,
            transaction_reference TEXT,
            FOREIGN KEY (billing_id) REFERENCES billing_records(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS predictive_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER NOT NULL,
            family_member_id INTEGER,
            alert_type TEXT NOT NULL,
            alert_message TEXT NOT NULL,
            severity TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE,
            FOREIGN KEY (family_member_id) REFERENCES family_members(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS emergency_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER NOT NULL,
            family_member_id INTEGER,
            trigger_text TEXT NOT NULL,
            severity TEXT NOT NULL,
            guidance TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE,
            FOREIGN KEY (family_member_id) REFERENCES family_members(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS patient_chat_state (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_user_id INTEGER UNIQUE NOT NULL,
            active_agent TEXT,
            context_json TEXT,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (patient_user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER NOT NULL,
            doctor_id INTEGER,
            appointment_id INTEGER,
            lab_test_request_id INTEGER,
            report_title TEXT NOT NULL,
            department TEXT,
            title TEXT NOT NULL,
            report_type TEXT NOT NULL,
            diagnosis TEXT,
            symptoms TEXT,
            medical_history TEXT,
            prescription TEXT,
            lab_results TEXT,
            doctor_notes TEXT,
            summary TEXT,
            detailed_content TEXT,
            file_path TEXT,
            report_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'ready',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE,
            FOREIGN KEY (doctor_id) REFERENCES doctors(id),
            FOREIGN KEY (appointment_id) REFERENCES appointments(id),
            FOREIGN KEY (lab_test_request_id) REFERENCES lab_test_requests(id)
        );

        CREATE TABLE IF NOT EXISTS chat_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            message TEXT NOT NULL,
            message_type TEXT DEFAULT 'text',
            metadata_json TEXT,
            session_id TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS role_chat_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            speaker TEXT NOT NULL,
            message TEXT NOT NULL,
            message_type TEXT DEFAULT 'text',
            metadata_json TEXT,
            session_id TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS admin_activity_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_user_id INTEGER,
            action_type TEXT NOT NULL,
            target_table TEXT,
            target_id TEXT,
            details TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (admin_user_id) REFERENCES users(id)
        );

        CREATE TABLE IF NOT EXISTS audit_logs (
            log_id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            user_name TEXT,
            role TEXT,
            action TEXT NOT NULL,
            module TEXT,
            description TEXT,
            timestamp TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_notifications_patient_read ON notifications(patient_id, is_read);
        CREATE INDEX IF NOT EXISTS idx_notifications_role_user_read ON notifications(audience_role, user_id, is_read);
        CREATE INDEX IF NOT EXISTS idx_symptom_history_patient_created ON symptom_analysis_history(patient_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_prescriptions_patient_status ON prescriptions(patient_id, status);
        CREATE INDEX IF NOT EXISTS idx_billing_patient_status ON billing_records(patient_id, payment_status);
        CREATE INDEX IF NOT EXISTS idx_predictive_alerts_patient_active ON predictive_alerts(patient_id, is_active);
        CREATE INDEX IF NOT EXISTS idx_reports_patient_date ON reports(patient_id, report_date DESC);
        CREATE INDEX IF NOT EXISTS idx_lab_requests_status ON lab_test_requests(workflow_status, priority, requested_date);
        CREATE INDEX IF NOT EXISTS idx_lab_requests_patient ON lab_test_requests(patient_id, requested_date DESC);
        CREATE INDEX IF NOT EXISTS idx_lab_requests_assigned_staff ON lab_test_requests(assigned_lab_staff_id, workflow_status);
        CREATE VIEW IF NOT EXISTS lab_requests AS
        SELECT
            id AS request_id,
            patient_name,
            test_type AS test_name,
            workflow_status AS status,
            requested_date AS created_time,
            COALESCE(due_at, datetime(requested_date, '+' || COALESCE(expected_tat_hours, 24) || ' hours')) AS expected_time,
            priority
        FROM lab_test_requests;
        CREATE INDEX IF NOT EXISTS idx_lab_results_test_id ON lab_test_results(test_id, abnormal_flag);
        CREATE INDEX IF NOT EXISTS idx_patient_history_patient_created ON patient_medical_history(patient_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_chat_history_patient_created ON chat_history(patient_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_inventory_location_stock_item_loc ON inventory_location_stock(inventory_item_id, location_id);
        CREATE INDEX IF NOT EXISTS idx_inventory_transfer_logs_created ON inventory_transfer_logs(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_reorder_requests_status_created ON reorder_requests(status, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_inventory_usage_events_created ON inventory_usage_events(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_inventory_audit_logs_created ON inventory_audit_logs(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_role_chat_history_user_created ON role_chat_history(user_id, role, created_at);
        CREATE INDEX IF NOT EXISTS idx_admin_activity_logs_admin_created ON admin_activity_logs(admin_user_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_audit_logs_timestamp ON audit_logs(timestamp DESC);
        CREATE INDEX IF NOT EXISTS idx_audit_logs_role_timestamp ON audit_logs(role, timestamp DESC);
        '''
    )

    for alter_sql in [
        "ALTER TABLE inventory_items ADD COLUMN min_stock_level INTEGER NOT NULL DEFAULT 25",
        "ALTER TABLE inventory_items ADD COLUMN max_stock_level INTEGER NOT NULL DEFAULT 500",
        "ALTER TABLE medical_records ADD COLUMN blood_pressure TEXT",
        "ALTER TABLE medical_records ADD COLUMN sugar_level TEXT",
        "ALTER TABLE medical_records ADD COLUMN pulse_rate TEXT",
        "ALTER TABLE medical_records ADD COLUMN oxygen_saturation TEXT",
        "ALTER TABLE medical_records ADD COLUMN weight TEXT",
        "ALTER TABLE medical_records ADD COLUMN temperature TEXT",
        "ALTER TABLE medical_records ADD COLUMN allergy_notes TEXT",
        "ALTER TABLE medical_records ADD COLUMN chronic_condition_notes TEXT",
        "ALTER TABLE medical_records ADD COLUMN clinical_notes TEXT",
        "ALTER TABLE medical_records ADD COLUMN recommendation TEXT",
        "ALTER TABLE medical_records ADD COLUMN updated_on TEXT",
        "ALTER TABLE prescriptions ADD COLUMN frequency TEXT",
        "ALTER TABLE prescriptions ADD COLUMN timing TEXT",
        "ALTER TABLE prescriptions ADD COLUMN remarks TEXT",
        "ALTER TABLE prescriptions ADD COLUMN prescribed_date TEXT",
        "ALTER TABLE prescriptions ADD COLUMN prescription_status TEXT",
        "ALTER TABLE lab_tests ADD COLUMN appointment_id INTEGER",
        "ALTER TABLE lab_tests ADD COLUMN priority TEXT",
        "ALTER TABLE lab_reports ADD COLUMN report_status TEXT",
        "ALTER TABLE lab_reports ADD COLUMN reviewed_by_doctor INTEGER",
        "ALTER TABLE lab_reports ADD COLUMN doctor_comment TEXT",
        "ALTER TABLE lab_reports ADD COLUMN uploaded_at TEXT",
        "ALTER TABLE lab_reports ADD COLUMN result_value TEXT",
        "ALTER TABLE lab_reports ADD COLUMN normal_range TEXT",
        "ALTER TABLE notifications ADD COLUMN notification_type TEXT",
        "ALTER TABLE notifications ADD COLUMN priority TEXT",
        "ALTER TABLE lab_test_requests ADD COLUMN expected_tat_hours INTEGER NOT NULL DEFAULT 24",
        "ALTER TABLE lab_test_requests ADD COLUMN actual_tat_minutes INTEGER",
        "ALTER TABLE lab_test_requests ADD COLUMN tat_breached INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE lab_test_requests ADD COLUMN ai_summary TEXT",
        "ALTER TABLE lab_test_requests ADD COLUMN follow_up_recommendation TEXT",
        "ALTER TABLE lab_test_requests ADD COLUMN criticality_level TEXT",
        "ALTER TABLE audit_logs ADD COLUMN user_id INTEGER",
        "ALTER TABLE audit_logs ADD COLUMN user_name TEXT",
        "ALTER TABLE audit_logs ADD COLUMN role TEXT",
        "ALTER TABLE audit_logs ADD COLUMN module TEXT",
        "ALTER TABLE audit_logs ADD COLUMN description TEXT",
    ]:
        try:
            cursor.execute(alter_sql)
        except sqlite3.OperationalError:
            pass

    cursor.executescript(
        '''
        CREATE TABLE IF NOT EXISTS diagnostic_insights (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lab_test_request_id INTEGER NOT NULL,
            report_id INTEGER,
            parameter_name TEXT,
            parameter_value TEXT,
            insight_type TEXT NOT NULL,
            severity TEXT NOT NULL DEFAULT 'Info',
            insight_text TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (lab_test_request_id) REFERENCES lab_test_requests(id) ON DELETE CASCADE,
            FOREIGN KEY (report_id) REFERENCES reports(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS critical_alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            alert_id TEXT UNIQUE NOT NULL,
            lab_test_request_id INTEGER NOT NULL,
            patient_id INTEGER,
            doctor_id INTEGER,
            severity TEXT NOT NULL,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            is_read INTEGER NOT NULL DEFAULT 0,
            acknowledged_by_user_id INTEGER,
            created_at TEXT NOT NULL,
            acknowledged_at TEXT,
            FOREIGN KEY (lab_test_request_id) REFERENCES lab_test_requests(id) ON DELETE CASCADE,
            FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE SET NULL,
            FOREIGN KEY (doctor_id) REFERENCES doctors(id) ON DELETE SET NULL,
            FOREIGN KEY (acknowledged_by_user_id) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS lab_report_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            version_id TEXT UNIQUE NOT NULL,
            report_id INTEGER NOT NULL,
            lab_test_request_id INTEGER,
            version_number INTEGER NOT NULL,
            report_content TEXT,
            ai_summary TEXT,
            follow_up_recommendation TEXT,
            change_reason TEXT,
            edited_by_user_id INTEGER,
            edited_by_role TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (report_id) REFERENCES reports(id) ON DELETE CASCADE,
            FOREIGN KEY (lab_test_request_id) REFERENCES lab_test_requests(id) ON DELETE SET NULL,
            FOREIGN KEY (edited_by_user_id) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS lab_slots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slot_id TEXT UNIQUE NOT NULL,
            slot_date TEXT NOT NULL,
            slot_time TEXT NOT NULL,
            lab_room TEXT,
            assigned_lab_staff_id INTEGER,
            status TEXT NOT NULL DEFAULT 'available',
            created_at TEXT NOT NULL,
            UNIQUE(slot_date, slot_time, lab_room),
            FOREIGN KEY (assigned_lab_staff_id) REFERENCES lab_staff(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS lab_appointments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            appointment_ref TEXT UNIQUE NOT NULL,
            patient_id INTEGER NOT NULL,
            doctor_id INTEGER,
            lab_test_request_id INTEGER,
            slot_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'Booked',
            reason TEXT,
            created_by_user_id INTEGER,
            created_by_role TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE,
            FOREIGN KEY (doctor_id) REFERENCES doctors(id) ON DELETE SET NULL,
            FOREIGN KEY (lab_test_request_id) REFERENCES lab_test_requests(id) ON DELETE SET NULL,
            FOREIGN KEY (slot_id) REFERENCES lab_slots(id) ON DELETE CASCADE,
            FOREIGN KEY (created_by_user_id) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS lab_packages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            package_code TEXT UNIQUE NOT NULL,
            package_name TEXT UNIQUE NOT NULL,
            description TEXT,
            expected_tat_hours INTEGER NOT NULL DEFAULT 24,
            is_active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS lab_package_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            package_id INTEGER NOT NULL,
            test_name TEXT NOT NULL,
            test_category TEXT,
            expected_tat_hours INTEGER NOT NULL DEFAULT 24,
            FOREIGN KEY (package_id) REFERENCES lab_packages(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS lab_inventory_usage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lab_test_request_id INTEGER,
            inventory_item_id INTEGER NOT NULL,
            quantity_used REAL NOT NULL,
            unit TEXT,
            used_by_user_id INTEGER,
            note TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (lab_test_request_id) REFERENCES lab_test_requests(id) ON DELETE SET NULL,
            FOREIGN KEY (inventory_item_id) REFERENCES inventory_items(id) ON DELETE CASCADE,
            FOREIGN KEY (used_by_user_id) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS lab_action_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action_type TEXT NOT NULL,
            entity_table TEXT NOT NULL,
            entity_id TEXT,
            old_value TEXT,
            new_value TEXT,
            actor_user_id INTEGER,
            actor_role TEXT,
            action_source TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (actor_user_id) REFERENCES users(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS consultations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            consultation_id TEXT UNIQUE NOT NULL,
            patient_id INTEGER NOT NULL,
            doctor_id INTEGER NOT NULL,
            appointment_id INTEGER,
            visit_date TEXT NOT NULL,
            symptoms TEXT,
            observations TEXT,
            provisional_diagnosis TEXT,
            diagnosis TEXT,
            treatment_plan TEXT,
            doctor_notes TEXT,
            follow_up_date TEXT,
            severity_level TEXT,
            consultation_status TEXT NOT NULL DEFAULT 'completed',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE,
            FOREIGN KEY (doctor_id) REFERENCES doctors(id),
            FOREIGN KEY (appointment_id) REFERENCES appointments(id)
        );

        CREATE TABLE IF NOT EXISTS doctor_availability (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            availability_id TEXT UNIQUE NOT NULL,
            doctor_id INTEGER NOT NULL,
            available_day TEXT NOT NULL,
            shift TEXT NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL,
            consultation_limit INTEGER NOT NULL DEFAULT 24,
            slot_duration_minutes INTEGER NOT NULL DEFAULT 30,
            leave_status INTEGER NOT NULL DEFAULT 0,
            emergency_available INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(doctor_id, available_day, shift),
            FOREIGN KEY (doctor_id) REFERENCES doctors(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS emergency_cases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            emergency_id TEXT UNIQUE NOT NULL,
            patient_id INTEGER NOT NULL,
            doctor_id INTEGER NOT NULL,
            case_type TEXT NOT NULL,
            severity TEXT NOT NULL,
            arrival_time TEXT NOT NULL,
            status TEXT NOT NULL,
            emergency_notes TEXT,
            action_taken TEXT,
            admission_required INTEGER NOT NULL DEFAULT 0,
            resolved_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE,
            FOREIGN KEY (doctor_id) REFERENCES doctors(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_consultations_doctor_visit ON consultations(doctor_id, visit_date DESC);
        CREATE INDEX IF NOT EXISTS idx_doctor_availability_doctor_day ON doctor_availability(doctor_id, available_day);
        CREATE INDEX IF NOT EXISTS idx_emergency_cases_doctor_status ON emergency_cases(doctor_id, status);
        CREATE INDEX IF NOT EXISTS idx_diagnostic_insights_test ON diagnostic_insights(lab_test_request_id, severity);
        CREATE INDEX IF NOT EXISTS idx_critical_alerts_created ON critical_alerts(created_at DESC, severity);
        CREATE INDEX IF NOT EXISTS idx_lab_appointments_slot_status ON lab_appointments(slot_id, status);
        CREATE INDEX IF NOT EXISTS idx_lab_report_versions_report ON lab_report_versions(report_id, version_number DESC);
        '''
    )

    ensure_chatbot_standard_schema(conn)

    cursor.execute(
        '''
        INSERT INTO app_metadata(key, value)
        VALUES ('schema_version', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        ''',
        (SCHEMA_VERSION,),
    )

    ensure_future_doctor_slots(conn)
    conn.commit()
    conn.close()
    ensure_doctor_role_master_data()


def seed_sample_data(force_reset=False):
    initialize_database(force_reset=force_reset)
    conn = get_db_connection()
    cursor = conn.cursor()

    existing_users = cursor.execute('SELECT COUNT(*) FROM users').fetchone()[0]
    if existing_users > 0 and not force_reset:
        conn.close()
        return

    if force_reset:
        cursor.executescript(
            '''
            DELETE FROM chat_history;
            DELETE FROM role_chat_history;
            DELETE FROM admin_activity_logs;
            DELETE FROM audit_logs;
            DELETE FROM inventory_audit_logs;
            DELETE FROM inventory_usage_events;
            DELETE FROM reorder_requests;
            DELETE FROM inventory_transfer_logs;
            DELETE FROM inventory_location_stock;
            DELETE FROM inventory_locations;
            DELETE FROM report_files;
            DELETE FROM patient_medical_history;
            DELETE FROM lab_test_results;
            DELETE FROM lab_status_history;
            DELETE FROM lab_test_requests;
            DELETE FROM reports;
            DELETE FROM emergency_events;
            DELETE FROM predictive_alerts;
            DELETE FROM payment_records;
            DELETE FROM billing_records;
            DELETE FROM medication_reminders;
            DELETE FROM prescriptions;
            DELETE FROM medical_records;
            DELETE FROM notifications;
            DELETE FROM symptom_analysis_history;
            DELETE FROM family_members;
            DELETE FROM patient_chat_state;
            DELETE FROM low_stock_alerts;
            DELETE FROM stock_issue_records;
            DELETE FROM purchase_records;
            DELETE FROM stock_batches;
            DELETE FROM inventory_items;
            DELETE FROM suppliers;
            DELETE FROM inventory_categories;
            DELETE FROM lab_reports;
            DELETE FROM lab_orders;
            DELETE FROM lab_tests;
            DELETE FROM lab_test_categories;
            DELETE FROM lab_staff;
            DELETE FROM labs;
            DELETE FROM beds;
            DELETE FROM appointments;
            DELETE FROM patients;
            DELETE FROM staff_members;
            DELETE FROM doctors;
            DELETE FROM users;
            DELETE FROM departments;
            '''
        )

    rng = random.Random(20260404)
    today = datetime.now().date()

    departments = [
        ('DEP001', 'Cardiology', '2nd Floor', '201', 'Cardiac sciences and interventional care'),
        ('DEP002', 'Neurology', '2nd Floor', '202', 'Neurological disorders and stroke care'),
        ('DEP003', 'Orthopedics', '3rd Floor', '301', 'Bones, joints, trauma, and rehabilitation'),
        ('DEP004', 'Pediatrics', '1st Floor', '101', 'Child health and immunization'),
        ('DEP005', 'Dermatology', '1st Floor', '102', 'Skin, hair, and allergy care'),
        ('DEP006', 'ENT', '1st Floor', '103', 'Ear, nose, and throat specialty'),
        ('DEP007', 'General Medicine', 'Ground Floor', '104', 'Primary internal medicine services'),
        ('DEP008', 'Gynecology', '2nd Floor', '203', 'Women health and antenatal care'),
        ('DEP009', 'Oncology', '4th Floor', '401', 'Cancer diagnostics and treatment'),
        ('DEP010', 'Urology', '3rd Floor', '302', 'Urinary tract and renal surgery'),
        ('DEP011', 'Nephrology', '3rd Floor', '303', 'Kidney disorders and dialysis'),
        ('DEP012', 'Pulmonology', '4th Floor', '402', 'Respiratory medicine and critical care'),
        ('DEP013', 'Psychiatry', '5th Floor', '501', 'Mental wellness and therapy'),
        ('DEP014', 'Ophthalmology', '1st Floor', '105', 'Vision care and eye procedures'),
        ('DEP015', 'Gastroenterology', '4th Floor', '403', 'Digestive system and liver care'),
        ('DEP016', 'Emergency', 'Ground Floor', 'ER1', '24/7 emergency and triage unit'),
    ]
    cursor.executemany(
        '''
        INSERT INTO departments(department_code, name, floor, extension, description)
        VALUES (?, ?, ?, ?, ?)
        ''',
        departments,
    )
    department_rows = cursor.execute('SELECT * FROM departments ORDER BY id').fetchall()
    department_map = {row['name']: row for row in department_rows}
    lab_seed = [
        ('LAB-CLN', 'Clinical Pathology', 'Pathology', 24),
        ('LAB-BIO', 'Biochemistry', 'Biochemistry', 18),
        ('LAB-MIC', 'Microbiology', 'Microbiology', 36),
        ('LAB-HEM', 'Hematology', 'Hematology', 16),
        ('LAB-SER', 'Serology', 'Serology', 20),
        ('LAB-RAD', 'Radiology', 'Radiology', 12),
    ]
    cursor.executemany(
        '''
        INSERT INTO labs(lab_code, lab_name, test_category, turnaround_hours)
        VALUES (?, ?, ?, ?)
        ''',
        lab_seed,
    )
    labs = cursor.execute('SELECT * FROM labs ORDER BY id').fetchall()
    lab_by_category = {row['test_category']: row for row in labs}

    def create_user(username, password, email, role, full_name, contact):
        cursor.execute(
            '''
            INSERT INTO users(username, password, email, role, full_name, contact, last_active)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ''',
            (username, password, email, role, full_name, contact, datetime.now().isoformat(sep=' ')),
        )
        return cursor.lastrowid

    create_user('admin', 'admin123', 'admin@medicore.demo', 'Administrator', 'System Administrator', '9100000001')
    create_user('reception.frontdesk', 'reception123', 'reception@medicore.demo', 'Administrator', 'Rhea Malhotra', '9100000003')

    lab_user_id = create_user('lab.tech', 'lab123', 'lab@medicore.demo', 'Lab', 'Sonal Bhatia', '9100000004')
    cursor.execute(
        '''
        INSERT INTO lab_staff(staff_code, full_name, phone, email, qualification, shift_start, shift_end, lab_id, user_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        ('LAB001', 'Sonal Bhatia', '9200000001', 'sonal.bhatia@medicore.demo', 'B.Sc MLT', '08:00', '16:00', lab_by_category['Pathology']['id'], lab_user_id),
    )

    extra_lab_staff = [
        ('LAB002', 'Aman Bedi', '9200000002', 'aman.bedi@medicore.demo', 'M.Sc Biochemistry', '09:00', '17:00'),
        ('LAB003', 'Pallavi Saxena', '9200000003', 'pallavi.saxena@medicore.demo', 'B.Sc MLT', '10:00', '18:00'),
        ('LAB004', 'Karan Dutta', '9200000004', 'karan.dutta@medicore.demo', 'B.Sc Microbiology', '08:00', '16:00'),
        ('LAB005', 'Harini Rajan', '9200000005', 'harini.rajan@medicore.demo', 'M.Sc Pathology', '11:00', '19:00'),
    ]
    for code, full_name, phone, email, qualification, shift_start, shift_end in extra_lab_staff:
        user_id = create_user(email.split('@')[0], 'lab123', email, 'Lab', full_name, phone)
        target_lab = labs[(sum(ord(ch) for ch in code) % len(labs))]
        cursor.execute(
            '''
            INSERT INTO lab_staff(staff_code, full_name, phone, email, qualification, shift_start, shift_end, lab_id, user_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (code, full_name, phone, email, qualification, shift_start, shift_end, target_lab['id'], user_id),
        )

    staff_directory = [
        ('STF001', 'Operations Admin', 'Administrator', '9300000001', 'ops.admin@medicore.demo', 'MBA Hospital Management', None),
        ('STF002', 'Kavya Sethi', 'Administrator', '9300000002', 'kavya.sethi@medicore.demo', 'B.Pharm', None),
        ('STF003', 'Ritesh Anand', 'Receptionist', '9300000003', 'ritesh.anand@medicore.demo', 'BBA', department_map['General Medicine']['id']),
    ]
    for staff_code, full_name, role, phone, email, qualification, department_id in staff_directory:
        user_id = create_user(email.split('@')[0], f'{role.lower().replace(" ", "")}123', email, role, full_name, phone)
        cursor.execute(
            '''
            INSERT INTO staff_members(staff_code, full_name, role, phone, email, qualification, shift_start, shift_end, department_id, user_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (staff_code, full_name, role, phone, email, qualification, '09:00', '17:00', department_id, user_id),
        )

    first_names = [
        'Aarav', 'Vivaan', 'Arjun', 'Ishaan', 'Aditya', 'Kabir', 'Anaya', 'Diya', 'Kiara', 'Myra',
        'Saanvi', 'Aadhya', 'Meera', 'Riya', 'Naina', 'Anika', 'Rahul', 'Nikhil', 'Kunal', 'Sameer',
        'Priya', 'Sneha', 'Anjali', 'Pooja', 'Ritu', 'Kavita', 'Vikram', 'Rohan', 'Neha', 'Shreya',
        'Amit', 'Siddharth', 'Tanvi', 'Ira', 'Tara', 'Samar', 'Reyansh', 'Vihaan', 'Rudra', 'Dev',
        'Harsh', 'Nivedita', 'Harini', 'Manoj', 'Sonia', 'Gaurav', 'Vivek', 'Deepak', 'Sonal', 'Raghav',
    ]
    last_names = [
        'Sharma', 'Patel', 'Mehta', 'Gupta', 'Reddy', 'Nair', 'Iyer', 'Joshi', 'Saxena', 'Kapoor',
        'Malhotra', 'Chopra', 'Agarwal', 'Mishra', 'Singh', 'Bhatia', 'Sethi', 'Verma', 'Desai', 'Rajan',
        'Khurana', 'Dutta', 'Bose', 'Kulkarni', 'Choudhary', 'Rao', 'Ghosh', 'Khan', 'Das', 'Pillai',
    ]
    genders = ['Male', 'Female']
    blood_groups = ['A+', 'A-', 'B+', 'B-', 'AB+', 'AB-', 'O+', 'O-']
    cities = ['Mumbai', 'Delhi', 'Pune', 'Bengaluru', 'Hyderabad', 'Chennai', 'Kolkata', 'Ahmedabad']
    visit_reasons = {
        'Cardiology': ['Chest discomfort review', 'Hypertension follow-up', 'ECG evaluation', 'Palpitations assessment'],
        'Neurology': ['Migraine evaluation', 'Seizure follow-up', 'Stroke risk review', 'Numbness workup'],
        'Orthopedics': ['Knee pain consultation', 'Fracture follow-up', 'Back pain evaluation', 'Shoulder mobility review'],
        'Pediatrics': ['Fever review', 'Vaccination consultation', 'Growth monitoring', 'Childhood asthma follow-up'],
        'Dermatology': ['Skin rash review', 'Acne treatment follow-up', 'Allergy patch review', 'Scalp infection evaluation'],
        'ENT': ['Sinusitis follow-up', 'Ear pain review', 'Hearing assessment', 'Tonsillitis consultation'],
        'General Medicine': ['Diabetes monitoring', 'Fever assessment', 'General weakness review', 'Thyroid follow-up'],
        'Gynecology': ['Antenatal checkup', 'Menstrual disorder review', 'PCOS follow-up', 'Postnatal review'],
        'Oncology': ['Chemotherapy follow-up', 'Biopsy review', 'Oncology consult', 'Symptom management visit'],
        'Urology': ['Kidney stone follow-up', 'UTI evaluation', 'Prostate review', 'Urinary retention consult'],
        'Nephrology': ['Renal function review', 'Dialysis follow-up', 'Proteinuria workup', 'Hypertension renal consult'],
        'Pulmonology': ['Asthma review', 'COPD follow-up', 'Chronic cough workup', 'Sleep apnea consult'],
        'Psychiatry': ['Anxiety review', 'Depression follow-up', 'Medication review', 'Sleep disorder consult'],
        'Ophthalmology': ['Vision screening', 'Cataract follow-up', 'Diabetic retinopathy review', 'Eye pain consult'],
        'Gastroenterology': ['Acidity follow-up', 'Liver profile review', 'IBS consultation', 'Abdominal pain workup'],
        'Emergency': ['Emergency triage review', 'Trauma follow-up', 'Acute infection reassessment', 'Observation review'],
    }
    diagnoses = {
        'Cardiology': ['Stable angina under observation', 'Blood pressure controlled with medication', 'Mild arrhythmia requires monitoring'],
        'Neurology': ['Migraine with aura', 'Peripheral neuropathy symptoms improving', 'Post-stroke rehab follow-up'],
        'Orthopedics': ['Early osteoarthritis management', 'Lumbar spondylosis under physiotherapy', 'Healed fracture with exercise plan'],
        'Pediatrics': ['Viral fever resolving well', 'Mild reactive airway disease', 'Routine developmental monitoring'],
        'Dermatology': ['Atopic dermatitis flare controlled', 'Acne vulgaris responding to therapy', 'Fungal infection improving'],
        'ENT': ['Sinusitis under treatment', 'Otitis media follow-up', 'Chronic tonsillitis review'],
        'General Medicine': ['Type 2 diabetes under review', 'Seasonal viral syndrome', 'Mild anemia on supplements'],
        'Gynecology': ['Routine antenatal monitoring', 'PCOS lifestyle management plan', 'Menorrhagia under medication'],
        'Oncology': ['Chemotherapy cycle tolerance review', 'Post-biopsy oncologic counseling', 'Symptom control clinic review'],
        'Urology': ['Renal calculus follow-up', 'Lower urinary tract symptoms management', 'UTI under antibiotics'],
        'Nephrology': ['Chronic kidney disease stage 2', 'Electrolyte imbalance under review', 'Dialysis schedule follow-up'],
        'Pulmonology': ['Moderate asthma maintenance', 'COPD inhaler optimization', 'Respiratory infection recovery'],
        'Psychiatry': ['Anxiety symptoms improving', 'Depressive episode monitoring', 'Sleep hygiene and medication review'],
        'Ophthalmology': ['Cataract surgery planning', 'Dry eye syndrome management', 'Glaucoma pressure follow-up'],
        'Gastroenterology': ['Gastritis under medication', 'Fatty liver counseling', 'IBS dietary management'],
        'Emergency': ['Post-emergency observation stable', 'Minor trauma follow-up', 'Acute dehydration recovered'],
    }
    doctor_qualifications = ['MBBS, MD', 'MBBS, DNB', 'MBBS, MS', 'MBBS, DM', 'MBBS, Fellowship']
    shift_windows = [('08:00', '14:00'), ('09:00', '15:00'), ('13:00', '19:00'), ('14:00', '20:00')]

    doctor_rows = []
    doctor_counter = 1
    name_counter = 0
    for department in department_rows:
        for slot in range(4):
            first = first_names[name_counter % len(first_names)]
            last = last_names[(name_counter // len(first_names)) % len(last_names)]
            full_name = f'Dr. {first} {last}'
            email_slug = f'{first.lower()}.{last.lower()}{doctor_counter}'
            phone = f'9400{doctor_counter:06d}'
            username = f'dr.{first.lower()}{doctor_counter}'
            user_id = create_user(username, 'doctor123', f'{email_slug}@medicore.demo', 'Doctor', full_name, phone)
            shift_start, shift_end = shift_windows[slot % len(shift_windows)]
            doctor_rows.append(
                (
                    f'DOC{doctor_counter:04d}', full_name, full_name, genders[doctor_counter % 2],
                    34 + (doctor_counter % 18), department['name'],
                    doctor_qualifications[doctor_counter % len(doctor_qualifications)],
                    6 + (doctor_counter % 15), phone, f'{email_slug}@medicore.demo',
                    500 + ((doctor_counter * 75) % 900), shift_start, shift_end,
                    'Available' if slot < 3 else 'On Leave', f'{department["extension"]}-{slot + 1}',
                    department['id'], department['name'], f'{shift_start}-{shift_end}',
                    f'IMC-{20260 + doctor_counter}', user_id,
                )
            )
            doctor_counter += 1
            name_counter += 1

    cursor.executemany(
        '''
        INSERT INTO doctors(
            doctor_id, name, full_name, gender, age, specialization, qualification,
            years_of_experience, phone, email, consultation_fee, shift_start, shift_end,
            availability_status, room_number, department_id, department, schedule,
            license_number, user_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        doctor_rows,
    )

    doctors = cursor.execute('SELECT * FROM doctors ORDER BY id').fetchall()

    disease_by_department = {
        'Dermatology': 'Skin disease (chronic dermatitis)',
        'Cardiology': 'Heart disease (stable angina)',
        'General Medicine': 'General fever / infection case',
        'Neurology': 'Migraine / neurological issue',
        'Orthopedics': 'Arthritis / chronic joint pain',
        'Pulmonology': 'Asthma',
        'ENT': 'ENT-related infection',
        'Nephrology': 'Chronic kidney disease',
        'Urology': 'Recurrent urinary tract disorder',
        'Gynecology': 'Thyroid disorder',
        'Pediatrics': 'Viral fever / pediatric infection',
    }
    chronic_by_disease = {
        'Skin disease (chronic dermatitis)': 'Atopic dermatitis with seasonal flare-ups',
        'Heart disease (stable angina)': 'Hyperlipidemia and intermittent chest discomfort',
        'Diabetes type 2': 'Type 2 diabetes mellitus (5 years)',
        'Hypertension': 'Essential hypertension',
        'Asthma': 'Allergic bronchial asthma',
        'Thyroid disorder': 'Hypothyroidism',
        'Arthritis / chronic joint pain': 'Early osteoarthritis',
        'Migraine / neurological issue': 'Chronic migraine',
        'ENT-related infection': 'Recurrent sinusitis',
        'General fever / infection case': 'Recurrent viral fever episodes',
    }
    patient_rows = []
    patient_counter = 1
    for doctor in doctors:
        symptoms_pool = visit_reasons[doctor['department']]
        diagnosis_pool = diagnoses[doctor['department']]
        for slot in range(15):
            first = first_names[(patient_counter + slot) % len(first_names)]
            last = last_names[(patient_counter * 2 + slot) % len(last_names)]
            full_name = f'{first} {last}'
            phone = f'9500{patient_counter:06d}'
            email = f'{first.lower()}.{last.lower()}{patient_counter}@mail.demo'
            user_id = create_user(f'patient{patient_counter:04d}', 'patient123', email, 'Patient', full_name, phone)
            dob = today - timedelta(days=(20 + (patient_counter % 45)) * 365 + (patient_counter % 240))
            registration_date = today - timedelta(days=patient_counter % 180)
            disease_condition = disease_by_department.get(doctor['department'], 'General fever / infection case')
            if patient_counter % 10 == 0:
                disease_condition = 'Diabetes type 2'
            elif patient_counter % 12 == 0:
                disease_condition = 'Hypertension'
            chronic_condition = chronic_by_disease.get(disease_condition, 'Needs periodic follow-up')
            allergies = ['No known allergies', 'Dust allergy', 'Pollen allergy', 'Penicillin allergy'][patient_counter % 4]
            patient_rows.append(
                (
                    f'PAT{patient_counter:04d}', full_name, full_name, 20 + (patient_counter % 45),
                    genders[patient_counter % 2], blood_groups[patient_counter % len(blood_groups)],
                    phone, phone, email,
                    f'{25 + (patient_counter % 90)}, Harmony Residency, Sector {(patient_counter % 12) + 1}',
                    cities[patient_counter % len(cities)],
                    f'{first_names[(patient_counter + 7) % len(first_names)]} {last}',
                    f'9600{patient_counter:06d}', dob.isoformat(), registration_date.isoformat(),
                    symptoms_pool[patient_counter % len(symptoms_pool)],
                    diagnosis_pool[patient_counter % len(diagnosis_pool)],
                    chronic_condition,
                    disease_condition,
                    allergies,
                    doctor['id'], doctor['department_id'], doctor['department'],
                    ['outpatient', 'outpatient', 'follow-up', 'discharged', 'inpatient'][patient_counter % 5],
                    user_id,
                )
            )
            patient_counter += 1

    cursor.executemany(
        '''
        INSERT INTO patients(
            patient_id, name, full_name, age, gender, blood_group, contact, phone, email,
            address, city, emergency_contact_name, emergency_contact_phone, date_of_birth,
            registration_date, symptoms, diagnosis_summary, chronic_conditions, disease_condition, allergies, assigned_doctor_id,
            assigned_department_id, department, status, user_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        patient_rows,
    )

    patients = cursor.execute('SELECT * FROM patients ORDER BY id').fetchall()
    patients_by_doctor = defaultdict(list)
    for patient in patients:
        patients_by_doctor[patient['assigned_doctor_id']].append(patient)

    active_slot_keys = set()
    token_tracker = defaultdict(int)
    appointment_rows = []
    appointment_counter = 1
    for doctor in doctors:
        shift_start_hour = int(doctor['shift_start'].split(':')[0])
        slots = [f'{hour:02d}:{minute:02d}' for hour in range(shift_start_hour, min(shift_start_hour + 6, 20)) for minute in (0, 30)]
        for patient in patients_by_doctor[doctor['id']]:
            for idx in range(2 + (patient['id'] % 2)):
                day_offset = rng.randint(-25, 20)
                date_value = today + timedelta(days=day_offset)
                slot = slots[(patient['id'] + idx) % len(slots)]
                while (doctor['id'], date_value.isoformat(), slot) in active_slot_keys:
                    date_value += timedelta(days=1)
                    slot = slots[(slots.index(slot) + 1) % len(slots)]
                active_slot_keys.add((doctor['id'], date_value.isoformat(), slot))
                token_tracker[(doctor['id'], date_value.isoformat())] += 1
                status = rng.choices(['Booked', 'Completed', 'Cancelled', 'No-Show', 'Rescheduled'], weights=[22, 45, 10, 8, 15])[0]
                if day_offset >= 0 and status == 'Completed':
                    status = 'Booked'
                appointment_rows.append(
                    (
                        f'APT{appointment_counter:05d}', patient['id'], patient['full_name'], doctor['id'],
                        doctor['full_name'], doctor['department_id'], doctor['department'],
                        date_value.isoformat(), slot, token_tracker[(doctor['id'], date_value.isoformat())],
                        status, ['New', 'Follow-up', 'Emergency'][appointment_counter % 3],
                        visit_reasons[doctor['department']][appointment_counter % len(visit_reasons[doctor['department']])],
                        diagnoses[doctor['department']][appointment_counter % len(diagnoses[doctor['department']])],
                        ['Reception', 'Patient Chatbot', 'Admin'][appointment_counter % 3],
                        'Recommended by availability engine' if status == 'Booked' else 'Continuity note generated',
                        datetime.now().isoformat(sep=' '),
                    )
                )
                appointment_counter += 1

    cursor.executemany(
        '''
        INSERT INTO appointments(
            appointment_id, patient_id, patient_name, doctor_id, doctor_name, department_id,
            department, appointment_date, appointment_time, token_number, status, visit_type,
            reason_for_visit, notes, booking_source, ai_insight, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        appointment_rows,
    )

    wards = [
        ('General Ward - A', department_map['General Medicine']['id'], 'General'),
        ('General Ward - B', department_map['General Medicine']['id'], 'General'),
        ('ICU', department_map['Emergency']['id'], 'Critical Care'),
        ('Pediatric Ward', department_map['Pediatrics']['id'], 'Specialty'),
        ('Maternity Ward', department_map['Gynecology']['id'], 'Specialty'),
        ('Private Suites', department_map['Cardiology']['id'], 'Private'),
    ]
    inpatient_patients = [p for p in patients if p['status'] == 'inpatient']
    bed_rows = []
    bed_counter = 1
    occupied_cursor = 0
    for ward_name, department_id, room_type in wards:
        for number in range(1, 9):
            patient = inpatient_patients[occupied_cursor] if occupied_cursor < len(inpatient_patients) and number % 3 != 0 else None
            status = 'Occupied' if patient else ('Maintenance' if number == 8 and 'ICU' in ward_name else 'Available')
            bed_rows.append(
                (
                    ward_name, f'BED-{bed_counter:03d}', status,
                    patient['id'] if patient else None,
                    patient['full_name'] if patient else None,
                    (today - timedelta(days=(occupied_cursor % 5) + 1)).isoformat() if patient else None,
                    (today + timedelta(days=(occupied_cursor % 6) + 2)).isoformat() if patient else None,
                    ('ICU monitoring advised' if 'ICU' in ward_name else 'Routine nursing observation') if patient else None,
                    department_id, room_type,
                )
            )
            if patient:
                occupied_cursor += 1
            bed_counter += 1

    cursor.executemany(
        '''
        INSERT INTO beds(
            ward_name, bed_number, status, patient_id, patient_name,
            admitted_date, estimated_discharge, ai_insight, department_id, room_type
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        bed_rows,
    )

    lab_categories = [
        ('Hematology', 'Blood and cell-based investigations'),
        ('Radiology', 'Imaging and scan-based diagnostics'),
        ('Biochemistry', 'Metabolic and chemistry panels'),
        ('Microbiology', 'Culture and infection testing'),
        ('Pathology', 'Histopathology and tissue diagnostics'),
    ]
    cursor.executemany('INSERT INTO lab_test_categories(category_name, description) VALUES (?, ?)', lab_categories)
    category_rows = cursor.execute('SELECT * FROM lab_test_categories ORDER BY id').fetchall()
    category_map = {row['category_name']: row for row in category_rows}
    test_catalog = [
        ('CBC', 'Complete Blood Count', 'Hematology', 550.0),
        ('LFT', 'Liver Function Test', 'Biochemistry', 900.0),
        ('KFT', 'Kidney Function Test', 'Biochemistry', 950.0),
        ('CRP', 'C-Reactive Protein', 'Hematology', 650.0),
        ('XRCH', 'Chest X-Ray', 'Radiology', 1200.0),
        ('MRIH', 'Brain MRI', 'Radiology', 6500.0),
        ('CTAB', 'CT Abdomen', 'Radiology', 5200.0),
        ('URAN', 'Urine Analysis', 'Microbiology', 400.0),
        ('TSH', 'Thyroid Profile', 'Biochemistry', 1100.0),
        ('HBA1', 'HbA1c', 'Hematology', 800.0),
    ]
    lab_staff_rows = cursor.execute('SELECT * FROM lab_staff ORDER BY id').fetchall()
    doctor_lookup = {doc['id']: doc for doc in doctors}
    patient_user_map = {p['id']: p['user_id'] for p in patients}
    patient_detail_map = {p['id']: p for p in patients}
    lab_staff_map = {row['id']: row for row in lab_staff_rows}
    lab_test_rows = []
    lab_order_rows = []
    lab_report_rows = []
    lab_counter = 1
    for patient in patients:
        if patient['id'] % 3 != 0:
            continue
        doctor = doctor_lookup[patient['assigned_doctor_id']]
        for test_index in range(1 + (patient['id'] % 2)):
            code, test_name, category_name, cost = test_catalog[(patient['id'] + test_index) % len(test_catalog)]
            category = category_map[category_name]
            order_date = today - timedelta(days=(patient['id'] + test_index) % 20)
            collected_date = order_date + timedelta(days=0 if category_name == 'Radiology' else 1)
            completed = (patient['id'] + test_index) % 4 != 0
            report_date = collected_date + timedelta(days=1 if completed else 0)
            flags = 'Abnormal' if completed and patient['id'] % 11 == 0 else 'Normal'
            status = 'Critical' if flags == 'Abnormal' else ('Completed' if completed else 'Processing')
            summary = f'{test_name} indicates values within expected range.' if flags == 'Normal' else f'{test_name} shows a clinically significant abnormal finding requiring review.'
            remarks = 'Urgent consultant follow-up advised.' if flags == 'Abnormal' else 'Correlate clinically with patient symptoms.'
            report_content = f'{test_name} performed for {patient["full_name"]}. Result summary: {summary} {remarks}'
            ai_analysis = 'AI triage flagged this report for priority physician review.' if flags == 'Abnormal' else 'AI review found no immediate red flags.'
            confidence = 92 if flags == 'Normal' else 97
            lab_staff = lab_staff_rows[(patient['id'] + test_index) % len(lab_staff_rows)]
            lab_test_rows.append(
                (
                    code, test_name, category['id'], category_name, patient['id'], patient['full_name'],
                    doctor['id'], order_date.isoformat(), collected_date.isoformat(),
                    report_date.isoformat() if completed else None, order_date.isoformat(), status,
                    test_name, flags, ai_analysis, confidence, report_content, summary, remarks, cost, lab_staff['id'],
                )
            )
            lab_order_rows.append(
                (
                    f'LABORD{lab_counter:05d}', lab_counter, patient['id'], doctor['id'],
                    order_date.isoformat(), collected_date.isoformat(), report_date.isoformat() if completed else None,
                    'completed' if completed else 'processing', remarks,
                )
            )
            lab_report_rows.append(
                (
                    f'LABREP{lab_counter:05d}', lab_counter, summary, remarks, report_content, flags, ai_analysis, confidence,
                )
            )
            lab_counter += 1

    cursor.executemany(
        '''
        INSERT INTO lab_tests(
            test_code, test_name, category_id, category, patient_id, patient_name, doctor_id,
            ordered_date, sample_collected_date, report_date, test_date, status, test_type,
            flags, ai_analysis, confidence, report_content, result_summary, remarks, cost, lab_staff_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        lab_test_rows,
    )
    cursor.executemany(
        '''
        INSERT INTO lab_orders(
            order_number, lab_test_id, patient_id, doctor_id, ordered_date, sample_collected_date,
            report_date, status, remarks
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        lab_order_rows,
    )
    cursor.executemany(
        '''
        INSERT INTO lab_reports(
            report_number, lab_test_id, result_summary, remarks, report_content, test_values, generated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ''',
        [
            (
                row[0], row[1], row[2], row[3], row[4], row[4][:160], datetime.now().isoformat(sep=' ')
            )
            for row in lab_report_rows
        ],
    )

    workflow_seed = []
    history_seed = []
    lab_notification_seed = []
    lab_now_iso = datetime.now().isoformat(sep=' ')
    for idx, lab_row in enumerate(lab_test_rows, start=1):
        (
            _test_code,
            _test_name,
            _category_id,
            _category_name,
            patient_id,
            patient_name,
            doctor_id,
            ordered_date,
            sample_collected_date,
            report_date,
            _test_date,
            status,
            test_type,
            _flags,
            _ai,
            _conf,
            _content,
            _summary,
            _remarks,
            _cost,
            _lab_staff_id,
        ) = lab_row

        status_cycle = ['Requested', 'Sample Collected', 'In Processing', 'Report Ready', 'Delivered']
        workflow_status = status_cycle[idx % len(status_cycle)]
        if status == 'Critical' and workflow_status in ('Requested', 'Sample Collected'):
            workflow_status = 'In Processing'

        sample_status = 'Pending'
        processing_status = 'Pending'
        result_status = 'Pending'
        if workflow_status in ('Sample Collected', 'In Processing', 'Report Ready', 'Delivered'):
            sample_status = 'Collected'
            processing_status = 'Pending'
            result_status = 'Pending'
        if workflow_status in ('In Processing', 'Report Ready', 'Delivered'):
            processing_status = 'Processing'
            result_status = 'Processing'
        if workflow_status in ('Report Ready', 'Delivered'):
            processing_status = 'Completed'
            result_status = 'Ready'
        if workflow_status == 'Delivered':
            result_status = 'Delivered'
        priority = 'Urgent' if status == 'Critical' else 'Normal'
        patient_row = patient_detail_map.get(patient_id)
        assigned_staff = lab_staff_map.get(_lab_staff_id)
        selected_lab = lab_by_category.get(_category_name) or labs[0]

        doctor_user = doctor_lookup[doctor_id]['user_id'] if doctor_id in doctor_lookup else None
        patient_user = patient_user_map.get(patient_id)

        request_dt = datetime.fromisoformat(ordered_date)
        sample_collected_at = None
        processing_started_at = None
        result_entered_at = None
        report_generated_at = None
        report_ready_at = None
        delivered_at = None
        if workflow_status in ('Sample Collected', 'In Processing', 'Report Ready', 'Delivered'):
            sample_collected_at = (request_dt + timedelta(hours=2)).isoformat(sep=' ')
        if workflow_status in ('In Processing', 'Report Ready', 'Delivered'):
            processing_started_at = (request_dt + timedelta(hours=5)).isoformat(sep=' ')
        if workflow_status in ('Report Ready', 'Delivered'):
            result_entered_at = (request_dt + timedelta(hours=20)).isoformat(sep=' ')
            report_generated_at = (request_dt + timedelta(hours=22)).isoformat(sep=' ')
            report_ready_at = (request_dt + timedelta(hours=24)).isoformat(sep=' ')
        if workflow_status == 'Delivered':
            delivered_at = (request_dt + timedelta(hours=30)).isoformat(sep=' ')

        due_at = (request_dt.date() + timedelta(days=1 if priority == 'Urgent' else 3)).isoformat()
        is_delayed = 1 if (workflow_status != 'Delivered' and datetime.fromisoformat(due_at).date() < today) else 0

        workflow_seed.append(
            (
                f'TEST{idx:05d}',
                idx,
                patient_id,
                patient_name,
                patient_row['age'] if patient_row else None,
                patient_row['gender'] if patient_row else None,
                doctor_id,
                doctor_lookup[doctor_id]['full_name'] if doctor_id in doctor_lookup else None,
                doctor_lookup[doctor_id]['department'] if doctor_id in doctor_lookup else None,
                selected_lab['id'],
                selected_lab['lab_name'],
                test_type,
                _category_name,
                priority,
                patient_row['symptoms'] if patient_row else test_type,
                ordered_date,
                None,
                'seed-doctor',
                sample_status,
                processing_status,
                result_status,
                workflow_status,
                'seed',
                doctor_user,
                assigned_staff['id'] if assigned_staff else None,
                doctor_user,
                'Lab',
                None,
                sample_collected_at,
                processing_started_at,
                result_entered_at,
                report_generated_at,
                report_ready_at,
                delivered_at,
                due_at,
                1,
                0,
                is_delayed,
                lab_now_iso,
                lab_now_iso,
            )
        )

        history_seed.append(
            (
                idx,
                None,
                workflow_status,
                sample_status,
                processing_status,
                result_status,
                doctor_user,
                'Lab',
                'Seeded workflow state',
                lab_now_iso,
            )
        )

        # Role-targeted lab notifications are generated during live workflow updates.

    cursor.executemany(
        '''
        INSERT INTO lab_test_requests(
            test_id, legacy_test_id, patient_id, patient_name, patient_age, gender, doctor_id, doctor_name, department,
            lab_id, lab_name, test_type, test_category, priority, symptoms_or_reason, requested_date, appointment_id, requested_by,
            sample_status, processing_status, result_status, workflow_status, requested_by_role, requested_by_user_id,
            assigned_lab_staff_id, updated_by_user_id, updated_by_role, report_id,
            sample_collected_at, processing_started_at, result_entered_at, report_generated_at, report_ready_at, delivered_at,
            due_at, correction_allowed, correction_count, is_delayed, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        workflow_seed,
    )

    cursor.executemany(
        '''
        INSERT INTO lab_status_history(
            lab_test_request_id, previous_status, new_status, sample_status, processing_status, result_status,
            updated_by_user_id, updated_by_role, note, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        history_seed,
    )

    ready_requests = cursor.execute(
        '''
        SELECT id, patient_id, report_id, test_type, workflow_status
        FROM lab_test_requests
        WHERE workflow_status IN ('Report Ready', 'Delivered')
        '''
    ).fetchall()
    result_rows = []
    history_rows = []
    for req in ready_requests:
        base_values = [
            ('Primary Marker', '12.4', '10-15', 'units', 0, 'Within range'),
            ('Secondary Marker', '5.8', '4-7', 'units', 0, 'Stable'),
        ]
        if 'MRI' in (req['test_type'] or '') or 'X-Ray' in (req['test_type'] or ''):
            base_values = [
                ('Observation', 'No acute abnormality', 'N/A', '', 0, 'Imaging reviewed'),
                ('Clinical Impression', 'Correlate clinically', 'N/A', '', 0, 'Non-critical findings'),
            ]
        for i, (name, value, normal_range, unit, abnormal, comments) in enumerate(base_values, start=1):
            result_rows.append(
                (
                    f"RES-{req['id']:05d}-{i}",
                    req['id'],
                    name,
                    value,
                    normal_range,
                    unit,
                    abnormal,
                    comments,
                    datetime.now().isoformat(sep=' '),
                )
            )
        history_rows.append(
            (
                req['patient_id'],
                req['report_id'],
                req['id'],
                'lab_report',
                f"{req['test_type']} report added to patient history",
                'Seeded from lab workflow readiness.',
                datetime.now().isoformat(sep=' '),
            )
        )

    cursor.executemany(
        '''
        INSERT INTO lab_test_results(
            result_id, test_id, parameter_name, parameter_value, normal_range, unit, abnormal_flag, comments, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        result_rows,
    )
    cursor.executemany(
        '''
        INSERT INTO patient_medical_history(
            patient_id, related_report_id, related_test_id, entry_type, title, details, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ''',
        history_rows,
    )

    inventory_categories = [
        ('Cardiac Medicines', 'medicine'),
        ('Critical Care Medicines', 'medicine'),
        ('Laboratory Consumables', 'consumable'),
        ('Surgical Consumables', 'consumable'),
        ('Protective Equipment', 'consumable'),
        ('Diagnostic Equipment', 'equipment'),
        ('Ward Essentials', 'consumable'),
        ('Respiratory Equipment', 'equipment'),
    ]
    cursor.executemany('INSERT INTO inventory_categories(category_name, item_type) VALUES (?, ?)', inventory_categories)
    inventory_category_rows = cursor.execute('SELECT * FROM inventory_categories ORDER BY id').fetchall()
    inventory_category_map = {row['category_name']: row for row in inventory_category_rows}

    supplier_rows = [
        ('SUP001', 'HealthLine Pharma', 'Mehul Shah', '9700000001', 'support@healthlinepharma.demo', 'MIDC Andheri', 'Mumbai'),
        ('SUP002', 'SteriSafe Medical', 'Tina George', '9700000002', 'orders@sterisafe.demo', 'Balanagar Industrial Area', 'Hyderabad'),
        ('SUP003', 'MediAxis Equipments', 'Anupam Das', '9700000003', 'sales@mediaxis.demo', 'Peenya', 'Bengaluru'),
        ('SUP004', 'Respira Care Supplies', 'Puneet Arora', '9700000004', 'hello@respiracare.demo', 'Okhla Phase 2', 'Delhi'),
        ('SUP005', 'BioTrack Diagnostics', 'Snehal Kulkarni', '9700000005', 'contact@biotrack.demo', 'Hinjewadi', 'Pune'),
        ('SUP006', 'General Ward Traders', 'Rachit Bansal', '9700000006', 'ops@gwt.demo', 'Vatva', 'Ahmedabad'),
    ]
    cursor.executemany(
        '''
        INSERT INTO suppliers(
            supplier_code, supplier_name, contact_person, phone, email, address, city
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ''',
        supplier_rows,
    )
    suppliers = cursor.execute('SELECT * FROM suppliers ORDER BY id').fetchall()
    supplier_map = {row['supplier_name']: row for row in suppliers}

    inventory_seed = [
        ('ITM001', 'MED-CARD-001', 'Aspirin 75mg', 'medicine', 'Cardiac Medicines', 'HealthLine Pharma', 180, 'Strip', 'ASP7501', today + timedelta(days=320), 60, 18.5, 28.0, 'Pharmacy Rack A1'),
        ('ITM002', 'MED-CARD-002', 'Atorvastatin 20mg', 'medicine', 'Cardiac Medicines', 'HealthLine Pharma', 92, 'Strip', 'ATR2003', today + timedelta(days=240), 50, 42.0, 60.0, 'Pharmacy Rack A2'),
        ('ITM003', 'MED-CC-003', 'Heparin Injection', 'medicine', 'Critical Care Medicines', 'SteriSafe Medical', 34, 'Vial', 'HEP3341', today + timedelta(days=150), 40, 120.0, 160.0, 'Cold Storage 1'),
        ('ITM004', 'MED-CC-004', 'Insulin Pen', 'medicine', 'Critical Care Medicines', 'HealthLine Pharma', 26, 'Unit', 'INS8830', today + timedelta(days=95), 35, 410.0, 480.0, 'Cold Storage 2'),
        ('ITM005', 'CON-LAB-005', 'CBC Tubes', 'consumable', 'Laboratory Consumables', 'BioTrack Diagnostics', 210, 'Box', 'CBC5510', today + timedelta(days=410), 90, 95.0, None, 'Lab Store L1'),
        ('ITM006', 'CON-LAB-006', 'Urine Containers', 'consumable', 'Laboratory Consumables', 'BioTrack Diagnostics', 160, 'Box', 'URI4420', today + timedelta(days=360), 70, 55.0, None, 'Lab Store L2'),
        ('ITM007', 'CON-SUR-007', 'Disposable Gloves', 'consumable', 'Surgical Consumables', 'SteriSafe Medical', 48, 'Box', 'GLV8801', today + timedelta(days=120), 65, 125.0, None, 'OT Store S1'),
        ('ITM008', 'CON-SUR-008', 'Surgical Masks', 'consumable', 'Protective Equipment', 'SteriSafe Medical', 280, 'Box', 'MSK1110', today + timedelta(days=220), 100, 70.0, None, 'Central Store P1'),
        ('ITM009', 'EQ-DIA-009', 'Portable ECG Machine', 'equipment', 'Diagnostic Equipment', 'MediAxis Equipments', 8, 'Unit', 'ECG2040', today + timedelta(days=680), 3, 42000.0, None, 'Equipment Bay D1'),
        ('ITM010', 'EQ-RES-010', 'Nebulizer Kit', 'equipment', 'Respiratory Equipment', 'Respira Care Supplies', 14, 'Unit', 'NEB7811', today + timedelta(days=500), 8, 2800.0, None, 'Respiratory Room R1'),
        ('ITM011', 'CON-WRD-011', 'Normal Saline 500ml', 'consumable', 'Ward Essentials', 'General Ward Traders', 58, 'Bottle', 'SAL5530', today + timedelta(days=75), 60, 36.0, None, 'Ward Store W1'),
        ('ITM012', 'CON-WRD-012', 'Adult Diapers', 'consumable', 'Ward Essentials', 'General Ward Traders', 84, 'Pack', 'ADP6602', today + timedelta(days=160), 35, 140.0, None, 'Ward Store W2'),
        ('ITM013', 'MED-GM-013', 'Metformin 500mg', 'medicine', 'Cardiac Medicines', 'HealthLine Pharma', 132, 'Strip', 'MET3342', today + timedelta(days=265), 55, 22.0, 30.0, 'Pharmacy Rack A3'),
        ('ITM014', 'MED-PUL-014', 'Salbutamol Inhaler', 'medicine', 'Critical Care Medicines', 'Respira Care Supplies', 39, 'Unit', 'SALB2210', today + timedelta(days=88), 40, 180.0, 240.0, 'Pharmacy Rack C1'),
        ('ITM015', 'CON-ENT-015', 'ENT Examination Set', 'equipment', 'Diagnostic Equipment', 'MediAxis Equipments', 5, 'Set', 'ENT0901', today + timedelta(days=720), 2, 8500.0, None, 'Equipment Bay D3'),
        ('ITM016', 'CON-GYN-016', 'Fetal Doppler Gel', 'consumable', 'Ward Essentials', 'General Ward Traders', 22, 'Bottle', 'FDG1202', today + timedelta(days=45), 25, 60.0, None, 'Maternity Store M1'),
    ]
    inventory_rows = []
    for item_id, item_code, item_name, item_type, category_name, supplier_name, quantity, unit, batch_number, expiry_date, reorder_level, purchase_price, selling_price, location in inventory_seed:
        category = inventory_category_map[category_name]
        supplier = supplier_map[supplier_name]
        min_stock_level = max(10, int(reorder_level * 0.7))
        max_stock_level = max(200, int(reorder_level * 6))
        status = 'In Stock'
        if quantity <= max(min_stock_level // 2, 20):
            status = 'Critical'
        elif quantity <= min_stock_level:
            status = 'Low Stock'
        prediction = 'Stock level healthy and rotation normal.'
        if status == 'Low Stock':
            prediction = f'Approval Needed: Restock +{max(min_stock_level, 40)} units before next weekly cycle.'
        if status == 'Critical':
            prediction = f'Approval Needed: Restock +{max(min_stock_level + 30, 80)} units immediately.'
        if (expiry_date - today).days <= 90:
            prediction = f'{prediction} Near-expiry batch should be prioritized for use.'
        inventory_rows.append(
            (
                item_id, item_code, item_name, item_type, category['id'], supplier['id'],
                quantity, unit, batch_number, expiry_date.isoformat(), reorder_level, min_stock_level, max_stock_level,
                purchase_price, selling_price, location, status, prediction, today.isoformat(),
            )
        )

    cursor.executemany(
        '''
        INSERT INTO inventory_items(
            item_id, item_code, item_name, item_type, category_id, supplier_id, quantity, unit,
            batch_number, expiry_date, reorder_level, min_stock_level, max_stock_level, purchase_price, selling_price,
            storage_location, availability_status, ai_prediction, last_updated
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        inventory_rows,
    )

    location_seed = [
        ('LOC-PHA', 'Pharmacy', 'pharmacy'),
        ('LOC-CEN', 'Central Store', 'central_store'),
        ('LOC-ICU', 'ICU Store', 'icu'),
        ('LOC-WRD', 'Ward Store', 'ward'),
        ('LOC-LAB', 'Lab Store', 'lab'),
    ]
    cursor.executemany(
        'INSERT INTO inventory_locations(location_code, location_name, location_type) VALUES (?, ?, ?)',
        location_seed,
    )
    location_rows = cursor.execute('SELECT * FROM inventory_locations ORDER BY id').fetchall()
    location_map = {row['location_name']: row for row in location_rows}

    inventory_items = cursor.execute('SELECT * FROM inventory_items ORDER BY id').fetchall()
    for item in inventory_items:
        batch_quantity = max(item['quantity'], item['reorder_level'])
        cursor.execute(
            '''
            INSERT INTO stock_batches(inventory_item_id, batch_number, quantity, expiry_date, received_date, purchase_price)
            VALUES (?, ?, ?, ?, ?, ?)
            ''',
            (
                item['id'], item['batch_number'] or f'BATCH-{item["id"]:03d}', batch_quantity,
                item['expiry_date'], (today - timedelta(days=15 + item['id'] % 20)).isoformat(), item['purchase_price'],
            ),
        )
        batch_id = cursor.lastrowid
        cursor.execute(
            '''
            INSERT INTO purchase_records(
                purchase_number, inventory_item_id, supplier_id, batch_id, quantity,
                purchase_date, purchase_price, total_cost
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (
                f'PO{item["id"]:05d}', item['id'], item['supplier_id'], batch_id, batch_quantity,
                (today - timedelta(days=20 + item['id'] % 25)).isoformat(),
                item['purchase_price'], batch_quantity * item['purchase_price'],
            ),
        )
        cursor.execute(
            '''
            INSERT INTO stock_issue_records(
                issue_number, inventory_item_id, batch_id, quantity_issued, issued_to_department_id,
                issued_to_ward, issue_date, issued_for, remarks
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (
                f'ISS{item["id"]:05d}', item['id'], batch_id, max(batch_quantity - item['quantity'], 0),
                department_rows[item['id'] % len(department_rows)]['id'], wards[item['id'] % len(wards)][0],
                (today - timedelta(days=5)).isoformat(), 'Routine ward consumption', 'Automated demo issue record',
            ),
        )
        expiry_near = item['expiry_date'] and (datetime.fromisoformat(item['expiry_date']).date() - today).days <= 90
        if item['availability_status'] in ('Low Stock', 'Critical') or expiry_near:
            cursor.execute(
                '''
                INSERT INTO low_stock_alerts(
                    inventory_item_id, batch_id, alert_date, current_quantity, reorder_level, alert_status, notes
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    item['id'], batch_id, today.isoformat(), item['quantity'], item['reorder_level'], 'Open',
                    'Near-expiry batch requires prioritised consumption.' if expiry_near else 'Low stock alert generated from reorder threshold.',
                ),
            )
        # Location-wise split for multi-location stock.
        default_loc_name = 'Central Store'
        if 'pharmacy' in (item['storage_location'] or '').lower():
            default_loc_name = 'Pharmacy'
        if 'lab' in (item['storage_location'] or '').lower():
            default_loc_name = 'Lab Store'
        if 'ward' in (item['storage_location'] or '').lower():
            default_loc_name = 'Ward Store'
        if 'icu' in (item['storage_location'] or '').lower():
            default_loc_name = 'ICU Store'
        primary = location_map.get(default_loc_name) or location_rows[0]
        remainder = max(item['quantity'] - int(item['quantity'] * 0.7), 0)
        primary_qty = item['quantity'] - remainder
        cursor.execute(
            '''
            INSERT INTO inventory_location_stock(inventory_item_id, location_id, quantity, updated_at)
            VALUES (?, ?, ?, ?)
            ''',
            (item['id'], primary['id'], primary_qty, datetime.now().isoformat(sep=' ')),
        )
        if remainder > 0:
            secondary = location_map['Central Store'] if primary['location_name'] != 'Central Store' else location_map['Ward Store']
            cursor.execute(
                '''
                INSERT INTO inventory_location_stock(inventory_item_id, location_id, quantity, updated_at)
                VALUES (?, ?, ?, ?)
                ''',
                (item['id'], secondary['id'], remainder, datetime.now().isoformat(sep=' ')),
            )
        if item['availability_status'] in ('Low Stock', 'Critical'):
            suggested_qty = max(item['max_stock_level'] - item['quantity'], item['min_stock_level'])
            cursor.execute(
                '''
                INSERT INTO reorder_requests(
                    inventory_item_id, supplier_id, current_quantity, suggested_quantity, threshold_quantity,
                    status, source, note, created_at
                )
                VALUES (?, ?, ?, ?, ?, 'Pending', 'auto', ?, ?)
                ''',
                (
                    item['id'],
                    item['supplier_id'],
                    item['quantity'],
                    suggested_qty,
                    item['min_stock_level'],
                    'Auto-generated from seeded threshold breach.',
                    datetime.now().isoformat(sep=' '),
                ),
            )

    # Seed advanced patient feature data
    family_seed = []
    symptom_seed = []
    notification_seed = list(lab_notification_seed)
    medical_seed = []
    prescription_seed = []
    billing_seed = []
    alert_seed = []
    now_iso = datetime.now().isoformat(sep=' ')
    patient_lookup = {p['id']: p for p in patients}

    for patient in patients[:120]:
        if patient['id'] % 18 == 0:
            family_seed.append(
                (
                    patient['user_id'],
                    'Mother' if patient['id'] % 2 == 0 else 'Child',
                    f"{patient['full_name'].split()[0]} Family Member",
                    max(8, patient['age'] - (20 if patient['id'] % 2 else 0)),
                    'Female' if patient['id'] % 2 == 0 else 'Male',
                    'O+',
                    f"95{patient['id']:08d}"[:10],
                    now_iso,
                )
            )

        severity = 'high' if patient['id'] % 23 == 0 else ('medium' if patient['id'] % 4 == 0 else 'low')
        emergency_flag = 1 if severity == 'high' else 0
        suggested_action = 'Emergency evaluation advised immediately.' if emergency_flag else 'Book consultation in the suggested department.'
        symptom_seed.append(
            (
                patient['id'],
                None,
                patient['symptoms'] or 'General checkup symptoms',
                severity,
                patient['assigned_department_id'],
                patient['department'],
                suggested_action,
                emergency_flag,
                'seed-rule-engine',
                now_iso,
            )
        )

    cursor.executemany(
        '''
        INSERT INTO family_members(patient_user_id, relation, full_name, age, gender, blood_group, phone, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        family_seed,
    )
    cursor.executemany(
        '''
        INSERT INTO symptom_analysis_history(
            patient_id, family_member_id, symptoms_text, severity, suggested_department_id, suggested_department,
            suggested_action, emergency_flag, analysis_source, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        symptom_seed,
    )

    appointment_rows = cursor.execute('SELECT * FROM appointments ORDER BY id DESC').fetchall()
    for appt in appointment_rows[:320]:
        patient = patient_lookup.get(appt['patient_id'])
        if not patient:
            continue
        notification_seed.append(
            (
                appt['patient_id'],
                None,
                'appointment',
                f"Appointment {appt['status']}",
                f"Your appointment with {appt['doctor_name']} is {appt['status']} on {appt['appointment_date']} at {appt['appointment_time']}.",
                0,
                now_iso,
            )
        )
        medical_seed.append(
            (
                appt['patient_id'],
                None,
                appt['id'],
                appt['doctor_id'],
                appt['department_id'],
                appt['appointment_date'],
                patient['diagnosis_summary'] or 'Follow-up review',
                appt['notes'] or 'Routine consultation notes.',
                'No known allergies',
                'Clinical observation and medication guidance.',
                f"APPT-{appt['appointment_id']}",
                now_iso,
            )
        )
        prescription_seed.append(
            (
                appt['patient_id'],
                None,
                appt['doctor_id'],
                appt['id'],
                'Paracetamol 650mg' if appt['id'] % 2 == 0 else 'Pantoprazole 40mg',
                '1 tablet',
                'After breakfast and dinner',
                5 + (appt['id'] % 7),
                'Take with water and do not skip dose.',
                1 if appt['id'] % 5 == 0 else 0,
                'active' if appt['appointment_date'] >= today.isoformat() else 'completed',
                appt['appointment_date'],
                (datetime.fromisoformat(appt['appointment_date']).date() + timedelta(days=7)).isoformat(),
                now_iso,
            )
        )
        consult = float(500 + (appt['id'] % 5) * 100)
        test_c = float(300 if appt['id'] % 3 == 0 else 0)
        med_c = float(250 if appt['id'] % 2 == 0 else 120)
        total = consult + test_c + med_c
        paid = total if appt['id'] % 4 == 0 else round(total * 0.4, 2)
        billing_seed.append(
            (
                appt['patient_id'],
                None,
                appt['id'],
                consult,
                test_c,
                med_c,
                total,
                paid,
                'paid' if paid >= total else 'pending',
                f'INV{appt["id"]:06d}',
                now_iso,
            )
        )

    cursor.executemany(
        '''
        INSERT INTO notifications(patient_id, family_member_id, category, title, message, is_read, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ''',
        notification_seed,
    )
    cursor.executemany(
        '''
        INSERT INTO medical_records(
            patient_id, family_member_id, appointment_id, doctor_id, department_id, record_date,
            diagnosis, doctor_notes, allergies, treatment_history, report_reference, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        medical_seed,
    )
    cursor.executemany(
        '''
        INSERT INTO prescriptions(
            patient_id, family_member_id, doctor_id, appointment_id, medicine_name, dosage, schedule,
            duration_days, instructions, refill_required, status, start_date, end_date, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        prescription_seed,
    )
    cursor.executemany(
        '''
        INSERT INTO billing_records(
            patient_id, family_member_id, appointment_id, consultation_charge, test_charge, medicine_charge,
            total_amount, paid_amount, payment_status, invoice_number, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        billing_seed,
    )

    reminder_rows = cursor.execute('SELECT id, medicine_name FROM prescriptions ORDER BY id').fetchall()
    cursor.executemany(
        '''
        INSERT INTO medication_reminders(prescription_id, reminder_time, reminder_message, is_active)
        VALUES (?, ?, ?, ?)
        ''',
        [
            (row['id'], '08:00', f"Time to take {row['medicine_name']}.", 1)
            for row in reminder_rows[:420]
        ] + [
            (row['id'], '20:00', f"Evening dose reminder: {row['medicine_name']}.", 1)
            for row in reminder_rows[:420]
        ],
    )

    bill_rows = cursor.execute('SELECT id, total_amount, paid_amount, payment_status, patient_id FROM billing_records').fetchall()
    cursor.executemany(
        '''
        INSERT INTO payment_records(billing_id, amount, payment_method, payment_status, paid_at, transaction_reference)
        VALUES (?, ?, ?, ?, ?, ?)
        ''',
        [
            (
                bill['id'],
                bill['paid_amount'],
                'UPI' if bill['id'] % 2 == 0 else 'Card',
                bill['payment_status'],
                now_iso,
                f"TXN{bill['id']:08d}",
            )
            for bill in bill_rows
            if bill['paid_amount'] > 0
        ],
    )

    for patient in patients:
        due_followup = patient['id'] % 7 == 0
        repeated_condition = patient['id'] % 11 == 0
        if due_followup:
            alert_seed.append(
                (
                    patient['id'],
                    None,
                    'follow_up_due',
                    'You are due for a follow-up consultation based on your previous visit timeline.',
                    'medium',
                    1,
                    now_iso,
                )
            )
        if repeated_condition:
            alert_seed.append(
                (
                    patient['id'],
                    None,
                    'trend_warning',
                    'Repeated symptoms detected across visits. Please consult your doctor for review.',
                    'high',
                    1,
                    now_iso,
                )
            )

    cursor.executemany(
        '''
        INSERT INTO predictive_alerts(patient_id, family_member_id, alert_type, alert_message, severity, is_active, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ''',
        alert_seed,
    )

    # Seed structured medical reports for dashboard/chatbot and PDF generation.
    appointment_by_patient = defaultdict(list)
    for row in appointment_rows:
        appointment_by_patient[row['patient_id']].append(row)
    report_seed = []
    for patient in patients[:260]:
        patient_appts = appointment_by_patient.get(patient['id'], [])
        latest_appt = patient_appts[0] if patient_appts else None
        doctor_id = latest_appt['doctor_id'] if latest_appt else patient['assigned_doctor_id']
        appointment_id = latest_appt['id'] if latest_appt else None
        disease = patient['disease_condition'] or patient['diagnosis_summary'] or 'General condition'
        title = f"{patient['department']} Medical Report"
        report_type = 'Dermatology' if 'skin' in disease.lower() else patient['department']
        diagnosis = patient['diagnosis_summary'] or disease
        summary = f"Patient diagnosed with {disease.lower()}. Follow-up and medication adherence advised."
        details = (
            f"Chief Complaint: {patient['symptoms'] or 'General symptoms'}\n\n"
            f"Assessment: Clinical findings are consistent with {disease.lower()}.\n\n"
            f"Diagnosis: {diagnosis}\n\n"
            "Medication Plan:\n"
            "- Continue prescribed medication as instructed.\n"
            "- Avoid known triggers and maintain hydration.\n"
            "- Report warning symptoms immediately.\n\n"
            "Lab Findings:\n"
            "- Correlate with most recent diagnostic panel.\n"
            "- Repeat tests during follow-up if clinically indicated.\n\n"
            "Doctor Notes:\n"
            f"- Patient status: {patient['status']}.\n"
            "- Follow-up visit recommended within 7 to 14 days.\n\n"
            "Follow-up Advice:\n"
            "- Maintain symptom diary.\n"
            "- Continue treatment compliance.\n"
            "- Visit emergency department for severe worsening."
        )
        if patient['id'] <= 5:
            # Intentionally long content for multi-page PDF validation.
            details += "\n\nDetailed Clinical Timeline:\n" + "\n".join(
                [f"- Day {i+1}: Observation and response noted in follow-up chart." for i in range(120)]
            )
        report_seed.append(
            (
                patient['id'],
                doctor_id,
                appointment_id,
                title,
                patient['department'],
                title,
                report_type,
                diagnosis,
                patient['symptoms'] or 'General symptoms',
                patient['chronic_conditions'] or patient['diagnosis_summary'],
                'Continue prescribed medicine and topical care as advised by doctor.',
                'Lab values reviewed and correlated clinically.',
                'Patient advised to maintain treatment adherence and hydration.',
                summary,
                details,
                None,
                (today - timedelta(days=patient['id'] % 14)).isoformat(),
                'ready',
                now_iso,
                now_iso,
            )
        )

    cursor.executemany(
        '''
        INSERT INTO reports(
            patient_id, doctor_id, appointment_id, report_title, department, title, report_type, diagnosis,
            symptoms, medical_history, prescription, lab_results, doctor_notes, summary, detailed_content,
            file_path, report_date, status, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        report_seed,
    )

    conn.commit()
    conn.close()


def ensure_doctor_role_master_data():
    conn = get_db_connection()
    cursor = conn.cursor()
    now = datetime.now()
    today = now.date()

    def upsert_user(username, password, email, role, full_name, contact):
        row = cursor.execute('SELECT id FROM users WHERE username = ?', (username,)).fetchone()
        if row:
            cursor.execute(
                '''
                UPDATE users
                SET password=?, email=?, role=?, full_name=?, contact=?, is_active=1, last_active=?
                WHERE id=?
                ''',
                (password, email, role, full_name, contact, now.isoformat(sep=' '), row['id']),
            )
            return row['id']
        cursor.execute(
            '''
            INSERT INTO users(username, password, email, role, full_name, contact, is_active, last_active)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?)
            ''',
            (username, password, email, role, full_name, contact, now.isoformat(sep=' ')),
        )
        return cursor.lastrowid

    def ensure_department(code, name, floor, extension):
        row = cursor.execute('SELECT id FROM departments WHERE lower(name)=?', (name.lower(),)).fetchone()
        if row:
            cursor.execute('UPDATE departments SET department_code=?, floor=?, extension=? WHERE id=?', (code, floor, extension, row['id']))
            return row['id']
        cursor.execute(
            'INSERT INTO departments(department_code,name,floor,extension,description) VALUES(?,?,?,?,?)',
            (code, name, floor, extension, f'{name} specialty department'),
        )
        return cursor.lastrowid

    cardio_dep = ensure_department('DEP001', 'Cardiology', '2nd Floor', '201')
    neuro_dep = ensure_department('DEP002', 'Neurology', '2nd Floor', '202')

    doctor_specs = [
        ('doctor1', 'doctor123', 'doctor1@hospital.com', 'Dr. Arun Kumar', 'DOC001', cardio_dep, 'Cardiology', 'Interventional Cardiologist', 'Morning', '09:00', '13:00', 8, 'C-101', '9876543210', 'Male', 41),
        ('doctor2', 'doctor123', 'doctor2@hospital.com', 'Dr. Meena Priya', 'DOC002', neuro_dep, 'Neurology', 'Senior Neurologist', 'Evening', '14:00', '19:00', 10, 'N-202', '9876543211', 'Female', 44),
    ]

    doctor_ids = {}
    for username, password, email, full_name, doctor_code, dep_id, dep_name, specialization, shift, shift_start, shift_end, exp, room, phone, gender, age in doctor_specs:
        user_id = upsert_user(username, password, email, 'Doctor', full_name, phone)
        row = cursor.execute('SELECT id FROM doctors WHERE doctor_id=? OR user_id=?', (doctor_code, user_id)).fetchone()
        conflict = cursor.execute('SELECT id FROM doctors WHERE doctor_id=? AND (user_id IS NULL OR user_id != ?)', (doctor_code, user_id)).fetchone()
        if conflict and (not row or conflict['id'] != row['id']):
            cursor.execute('UPDATE doctors SET doctor_id=? WHERE id=?', (f'LEG{conflict["id"]:04d}', conflict['id']))
        payload = (
            full_name, full_name, gender, age, specialization, 'MBBS, MD', exp, phone, email,
            900.0 if doctor_code == 'DOC001' else 1100.0, shift_start, shift_end, 'Active',
            room, dep_id, dep_name, f'{shift_start}-{shift_end} ({shift})',
            f'IMC-{doctor_code}-{2000 + exp}', user_id,
        )
        if row:
            cursor.execute(
                '''
                UPDATE doctors
                SET doctor_id=?, name=?, full_name=?, gender=?, age=?, specialization=?, qualification=?,
                    years_of_experience=?, phone=?, email=?, consultation_fee=?, shift_start=?, shift_end=?,
                    availability_status=?, room_number=?, department_id=?, department=?, schedule=?,
                    license_number=?, user_id=?
                WHERE id=?
                ''',
                (doctor_code, *payload, row['id']),
            )
            doctor_ids[doctor_code] = row['id']
        else:
            cursor.execute(
                '''
                INSERT INTO doctors(
                    doctor_id, name, full_name, gender, age, specialization, qualification, years_of_experience,
                    phone, email, consultation_fee, shift_start, shift_end, availability_status, room_number,
                    department_id, department, schedule, license_number, user_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (doctor_code, *payload),
            )
            doctor_ids[doctor_code] = cursor.lastrowid

    # Availability (Mon-Sat).
    for doctor_code, shift, start_t, end_t in [('DOC001', 'Morning', '09:00', '13:00'), ('DOC002', 'Evening', '14:00', '19:00')]:
        for day in ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'):
            aid = f'{doctor_code}-{day[:3].upper()}'
            row = cursor.execute('SELECT id FROM doctor_availability WHERE availability_id = ?', (aid,)).fetchone()
            if row:
                cursor.execute(
                    '''
                    UPDATE doctor_availability
                    SET doctor_id=?, available_day=?, shift=?, start_time=?, end_time=?, consultation_limit=?,
                        slot_duration_minutes=?, leave_status=?, emergency_available=?, updated_at=?
                    WHERE id=?
                    ''',
                    (doctor_ids[doctor_code], day, shift, start_t, end_t, 18, 30, 0, 1, now.isoformat(sep=' '), row['id']),
                )
            else:
                cursor.execute(
                    '''
                    INSERT INTO doctor_availability(
                        availability_id, doctor_id, available_day, shift, start_time, end_time, consultation_limit,
                        slot_duration_minutes, leave_status, emergency_available, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''',
                    (aid, doctor_ids[doctor_code], day, shift, start_t, end_t, 18, 30, 0, 1, now.isoformat(sep=' '), now.isoformat(sep=' ')),
                )

    names_doc1 = ['Ravi Menon', 'Ananya Raj', 'Kishore Patel', 'Divya Nair', 'Prateek Sinha', 'Harini Das', 'Samar Gupta', 'Ishita Rao', 'Dev Pillai', 'Pooja Bhat']
    names_doc2 = ['Mehul Joshi', 'Nivetha Krish', 'Rohit Dutta', 'Sahana Iyer', 'Varun Kamat', 'Ankita Sen', 'Siddharth Jain', 'Deepa Reddy', 'Gaurav Malik', 'Ritika Bose']
    conditions = ['Diabetes', 'Hypertension', 'Asthma', 'Migraine', 'Chest pain history', 'Thyroid issues', 'Epilepsy follow-up', 'Post-surgery review', 'General consultation', 'Hypertension']
    chronic_pool = ['Type 2 diabetes', 'Essential hypertension', 'Allergic asthma', 'Chronic migraine', 'Coronary artery disease', 'Hypothyroidism', 'Seizure disorder', 'Post-op recovery', 'General observation', 'BP monitoring']
    allergies_pool = ['No known allergies', 'Pollen allergy', 'Dust allergy', 'Penicillin allergy']
    blood_groups = ['A+', 'B+', 'O+', 'AB+', 'A-', 'B-', 'O-', 'AB-']

    def upsert_patient(index, doctor_code, name, dep_name, dep_id):
        code = f'{"D1" if doctor_code=="DOC001" else "D2"}P{index:03d}'
        phone_base = '9811' if doctor_code == 'DOC001' else '9821'
        phone = f'{phone_base}{index:06d}'[:10]
        email = f'{code.lower()}@hospital.com'
        user_id = upsert_user(f'{code.lower()}_user', 'patient123', email, 'Patient', name, phone)
        cond = conditions[(index - 1) % len(conditions)]
        row = cursor.execute('SELECT id FROM patients WHERE patient_id = ?', (code,)).fetchone()
        payload = (
            name, name, 28 + (index * 2), 'Female' if index % 2 == 0 else 'Male', blood_groups[(index - 1) % len(blood_groups)],
            phone, phone, email, f'{20 + index} Health Street, {dep_name} Nagar',
            'Chennai' if dep_name == 'Cardiology' else 'Bengaluru',
            f'Contact {name.split()[0]}', f'99{phone[2:]}',
            (today - timedelta(days=(28 + index) * 365)).isoformat(),
            (today - timedelta(days=30 + index)).isoformat(),
            f'{cond} follow-up symptoms', f'{cond} under review', chronic_pool[(index - 1) % len(chronic_pool)],
            cond, allergies_pool[(index - 1) % len(allergies_pool)], doctor_ids[doctor_code], dep_id, dep_name, 'follow-up', user_id,
        )
        if row:
            cursor.execute(
                '''
                UPDATE patients
                SET name=?, full_name=?, age=?, gender=?, blood_group=?, contact=?, phone=?, email=?, address=?, city=?,
                    emergency_contact_name=?, emergency_contact_phone=?, date_of_birth=?, registration_date=?, symptoms=?,
                    diagnosis_summary=?, chronic_conditions=?, disease_condition=?, allergies=?, assigned_doctor_id=?,
                    assigned_department_id=?, department=?, status=?, user_id=?
                WHERE id=?
                ''',
                (*payload, row['id']),
            )
            return row['id']
        cursor.execute(
            '''
            INSERT INTO patients(
                patient_id, name, full_name, age, gender, blood_group, contact, phone, email, address, city,
                emergency_contact_name, emergency_contact_phone, date_of_birth, registration_date, symptoms, diagnosis_summary,
                chronic_conditions, disease_condition, allergies, assigned_doctor_id, assigned_department_id, department, status, user_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (code, *payload),
        )
        return cursor.lastrowid

    d1_patients = [upsert_patient(i, 'DOC001', n, 'Cardiology', cardio_dep) for i, n in enumerate(names_doc1, start=1)]
    d2_patients = [upsert_patient(i, 'DOC002', n, 'Neurology', neuro_dep) for i, n in enumerate(names_doc2, start=1)]

    def seed_appointments(doctor_code, doctor_name, dep_id, dep_name, patient_ids, times, prefix):
        offsets = [-12, -10, -8, -6, -4, 0, 0, 0, 2, 3, 5, 7]
        for i in range(1, 13):
            patient_id = patient_ids[(i - 1) % len(patient_ids)]
            appt_id = f'{prefix}-APT-{i:03d}'
            appt_date = (today + timedelta(days=offsets[i - 1])).isoformat()
            appt_time = times[(i - 1) % len(times)]
            status = 'Booked'
            if offsets[i - 1] < 0:
                status = 'Completed' if i % 4 else 'Cancelled'
            patient_name = cursor.execute('SELECT full_name FROM patients WHERE id = ?', (patient_id,)).fetchone()['full_name']
            row = cursor.execute('SELECT id FROM appointments WHERE appointment_id = ?', (appt_id,)).fetchone()
            values = (
                patient_id, patient_name, doctor_ids[doctor_code], doctor_name, dep_id, dep_name, appt_date, appt_time, i,
                status, ['new', 'follow-up', 'review', 'emergency'][i % 4], f'{dep_name} review', f'Seeded {dep_name} appointment',
                'doctor-seed', 'Seeded for doctor workflow', now.isoformat(sep=' '),
            )
            if row:
                cursor.execute(
                    '''
                    UPDATE appointments
                    SET patient_id=?, patient_name=?, doctor_id=?, doctor_name=?, department_id=?, department=?, appointment_date=?,
                        appointment_time=?, token_number=?, status=?, visit_type=?, reason_for_visit=?, notes=?, booking_source=?,
                        ai_insight=?, created_at=?
                    WHERE id=?
                    ''',
                    (*values, row['id']),
                )
            else:
                cursor.execute(
                    '''
                    INSERT INTO appointments(
                        appointment_id, patient_id, patient_name, doctor_id, doctor_name, department_id, department,
                        appointment_date, appointment_time, token_number, status, visit_type, reason_for_visit, notes,
                        booking_source, ai_insight, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''',
                    (appt_id, *values),
                )

    seed_appointments('DOC001', 'Dr. Arun Kumar', cardio_dep, 'Cardiology', d1_patients, ['09:00', '09:30', '10:00', '10:30', '11:00', '11:30', '12:00', '12:30'], 'DOC1')
    seed_appointments('DOC002', 'Dr. Meena Priya', neuro_dep, 'Neurology', d2_patients, ['14:00', '14:30', '15:00', '15:30', '16:00', '16:30', '17:00', '18:00'], 'DOC2')

    all_patients = [('DOC001', d1_patients, cardio_dep), ('DOC002', d2_patients, neuro_dep)]
    meds = ['Aspirin 75mg', 'Atorvastatin 20mg', 'Metoprolol 25mg', 'Paracetamol 650mg', 'Pantoprazole 40mg', 'Levetiracetam 500mg', 'Thyroxine 50mcg', 'Vitamin D3', 'Amoxiclav 625mg']
    for doctor_code, patient_ids, dep_id in all_patients:
        doctor_id = doctor_ids[doctor_code]
        for idx, patient_id in enumerate(patient_ids, start=1):
            appt = cursor.execute(
                'SELECT id, appointment_date FROM appointments WHERE patient_id=? AND doctor_id=? ORDER BY appointment_date DESC, appointment_time DESC LIMIT 1',
                (patient_id, doctor_id),
            ).fetchone()
            visit_date = appt['appointment_date'] if appt else today.isoformat()
            cons_id = f'CONS-{doctor_code}-{idx:03d}'
            cons_row = cursor.execute('SELECT id FROM consultations WHERE consultation_id = ?', (cons_id,)).fetchone()
            if cons_row:
                cursor.execute(
                    '''
                    UPDATE consultations
                    SET patient_id=?, doctor_id=?, appointment_id=?, visit_date=?, symptoms=?, observations=?, diagnosis=?,
                        treatment_plan=?, doctor_notes=?, follow_up_date=?, severity_level=?, consultation_status=?, updated_at=?
                    WHERE id=?
                    ''',
                    (
                        patient_id, doctor_id, appt['id'] if appt else None, visit_date,
                        'Chest discomfort follow-up' if doctor_code == 'DOC001' else 'Headache / neuro follow-up',
                        'Vitals stable', 'Stable diagnosis', 'Continue current plan', 'Reviewed in OPD',
                        (today + timedelta(days=7 + idx)).isoformat(), 'Moderate', 'completed', now.isoformat(sep=' '), cons_row['id'],
                    ),
                )
            else:
                cursor.execute(
                    '''
                    INSERT INTO consultations(
                        consultation_id, patient_id, doctor_id, appointment_id, visit_date, symptoms, observations,
                        provisional_diagnosis, diagnosis, treatment_plan, doctor_notes, follow_up_date, severity_level,
                        consultation_status, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''',
                    (
                        cons_id, patient_id, doctor_id, appt['id'] if appt else None, visit_date,
                        'Chest discomfort follow-up' if doctor_code == 'DOC001' else 'Headache / neuro follow-up',
                        'Vitals stable',
                        'Provisional review', 'Stable diagnosis', 'Continue current plan', 'Reviewed in OPD',
                        (today + timedelta(days=7 + idx)).isoformat(), 'Moderate', 'completed', now.isoformat(sep=' '), now.isoformat(sep=' '),
                    ),
                )

            med_name = meds[(idx - 1) % len(meds)]
            rx_exists = cursor.execute(
                '''
                SELECT id FROM prescriptions
                WHERE patient_id=? AND doctor_id=? AND medicine_name=? AND start_date=?
                LIMIT 1
                ''',
                (patient_id, doctor_id, med_name, today.isoformat()),
            ).fetchone()
            if not rx_exists:
                cursor.execute(
                    '''
                    INSERT INTO prescriptions(
                        patient_id, doctor_id, appointment_id, medicine_name, dosage, schedule, duration_days, instructions,
                        refill_required, status, start_date, end_date, created_at, frequency, timing, remarks, prescribed_date, prescription_status
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 'active', ?, ?, ?, ?, ?, ?, ?, 'active')
                    ''',
                    (
                        patient_id, doctor_id, appt['id'] if appt else None, med_name,
                        '1 tablet', 'Twice daily', 5 + (idx % 5), 'Take with water',
                        today.isoformat(), (today + timedelta(days=7)).isoformat(), now.isoformat(sep=' '),
                        'BD', 'After food', 'Seeded doctor prescription', today.isoformat(),
                    ),
                )

            ref_code = f'MR-{doctor_code}-{idx:03d}'
            mr_exists = cursor.execute('SELECT id FROM medical_records WHERE report_reference=? LIMIT 1', (ref_code,)).fetchone()
            if not mr_exists:
                cursor.execute(
                    '''
                    INSERT INTO medical_records(
                        patient_id, appointment_id, doctor_id, department_id, record_date, diagnosis, doctor_notes, allergies,
                        treatment_history, report_reference, created_at, blood_pressure, sugar_level, pulse_rate,
                        oxygen_saturation, weight, temperature, allergy_notes, chronic_condition_notes, clinical_notes,
                        recommendation, updated_on
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''',
                    (
                        patient_id, appt['id'] if appt else None, doctor_id, dep_id, visit_date, 'Clinical review complete',
                        'Patient condition stable', 'No known allergies', 'Medicine adherence improved', ref_code,
                        now.isoformat(sep=' '), f'{118 + idx}/{78 + (idx % 8)}', f'{92 + idx} mg/dL', f'{70 + idx} bpm',
                        f'{97 + (idx % 2)}%', f'{56 + idx} kg', '98.4 F', 'No new allergies', 'Chronic condition monitored',
                        'Clinical notes updated', 'Follow-up in 1 week', now.isoformat(sep=' '),
                    ),
                )

    # Emergency cases and role notifications.
    emergency_rows = [
        ('EMR-DOC001-001', d1_patients[0], doctor_ids['DOC001'], 'Acute chest pain', 'High', 'Open', 'ECG changes noted', 'Cardiac emergency protocol', 1),
        ('EMR-DOC001-002', d1_patients[3], doctor_ids['DOC001'], 'Syncope', 'Moderate', 'In Progress', 'Observation ongoing', 'Telemetry monitoring', 0),
        ('EMR-DOC002-001', d2_patients[1], doctor_ids['DOC002'], 'Seizure recurrence', 'High', 'Open', 'Post-ictal confusion', 'Emergency anticonvulsant started', 1),
        ('EMR-DOC002-002', d2_patients[4], doctor_ids['DOC002'], 'Acute severe migraine', 'Moderate', 'In Progress', 'Neurological pain crisis', 'Urgent neurology assessment', 0),
    ]
    for em_id, patient_id, doctor_id, case_type, severity, status, notes, action, admit in emergency_rows:
        row = cursor.execute('SELECT id FROM emergency_cases WHERE emergency_id=?', (em_id,)).fetchone()
        if row:
            cursor.execute(
                '''
                UPDATE emergency_cases
                SET patient_id=?, doctor_id=?, case_type=?, severity=?, arrival_time=?, status=?, emergency_notes=?,
                    action_taken=?, admission_required=?, updated_at=?
                WHERE id=?
                ''',
                (patient_id, doctor_id, case_type, severity, (now - timedelta(hours=2)).isoformat(sep=' '), status, notes, action, admit, now.isoformat(sep=' '), row['id']),
            )
        else:
            cursor.execute(
                '''
                INSERT INTO emergency_cases(
                    emergency_id, patient_id, doctor_id, case_type, severity, arrival_time, status, emergency_notes,
                    action_taken, admission_required, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (em_id, patient_id, doctor_id, case_type, severity, (now - timedelta(hours=2)).isoformat(sep=' '), status, notes, action, admit, now.isoformat(sep=' '), now.isoformat(sep=' ')),
            )

    for doctor_code, doctor_id, title_name in [('DOC001', doctor_ids['DOC001'], 'Dr. Arun Kumar'), ('DOC002', doctor_ids['DOC002'], 'Dr. Meena Priya')]:
        user_id = cursor.execute('SELECT user_id FROM doctors WHERE id=?', (doctor_id,)).fetchone()['user_id']
        seeds = [
            ('new appointment booked', 'appointment', 'medium'),
            ('appointment cancelled', 'appointment', 'medium'),
            ('emergency patient assigned', 'emergency', 'high'),
            ('lab report ready', 'lab', 'medium'),
            ('patient waiting for consultation', 'waiting', 'high'),
        ]
        for i, (title, ntype, prio) in enumerate(seeds, start=1):
            notif_exists = cursor.execute(
                '''
                SELECT id FROM notifications
                WHERE doctor_id=? AND audience_role='Doctor' AND title=? AND date(created_at)=date(?)
                LIMIT 1
                ''',
                (doctor_id, title.title(), now.isoformat(sep=' ')),
            ).fetchone()
            if not notif_exists:
                cursor.execute(
                    '''
                    INSERT INTO notifications(
                        doctor_id, user_id, audience_role, category, title, message, is_read, created_at, notification_type, priority
                    )
                    VALUES (?, ?, 'Doctor', ?, ?, ?, 0, ?, ?, ?)
                    ''',
                    (
                        doctor_id, user_id, ntype, title.title(),
                        f'{title.title()} for {title_name}.',
                        (now - timedelta(minutes=i * 9)).isoformat(sep=' '), ntype, prio,
                    ),
                )

    # Lab & diagnostic interaction seed for both doctors.
    test_names = ['CBC', 'Blood Sugar', 'Lipid Profile', 'ECG', 'MRI Brain', 'CT Scan', 'Thyroid Profile', 'Urine Routine', 'Liver Function Test']
    cat_row = cursor.execute('SELECT id, category_name FROM lab_test_categories ORDER BY id LIMIT 1').fetchone()
    if not cat_row:
        cursor.execute(
            '''
            INSERT INTO lab_test_categories(category_name, description)
            VALUES (?, ?)
            ''',
            ('Diagnostics', 'Default diagnostic category created during database initialization.'),
        )
        cat_row = cursor.execute('SELECT id, category_name FROM lab_test_categories ORDER BY id LIMIT 1').fetchone()
    for doctor_code, patient_ids in [('DOC001', d1_patients), ('DOC002', d2_patients)]:
        doctor_id = doctor_ids[doctor_code]
        doc_name = 'Dr. Arun Kumar' if doctor_code == 'DOC001' else 'Dr. Meena Priya'
        dep_name = 'Cardiology' if doctor_code == 'DOC001' else 'Neurology'
        for i, patient_id in enumerate(patient_ids[:6], start=1):
            patient_name = cursor.execute('SELECT full_name FROM patients WHERE id=?', (patient_id,)).fetchone()['full_name']
            code = f'{doctor_code}-LAB-{i:03d}'
            existing = cursor.execute('SELECT id FROM lab_tests WHERE test_code=?', (code,)).fetchone()
            status = 'Completed' if i % 2 == 0 else 'Processing'
            if existing:
                test_id = existing['id']
                cursor.execute(
                    '''
                    UPDATE lab_tests
                    SET patient_id=?, patient_name=?, doctor_id=?, ordered_date=?, test_date=?, status=?, test_name=?,
                        test_type=?, category=?, flags=?, remarks=?, result_summary=?, priority=?
                    WHERE id=?
                    ''',
                    (
                        patient_id, patient_name, doctor_id, (today - timedelta(days=i)).isoformat(),
                        (today - timedelta(days=i)).isoformat(), status, test_names[(i - 1) % len(test_names)],
                        test_names[(i - 1) % len(test_names)], 'Diagnostics', 'Normal', 'Seeded lab order',
                        'Pending review' if status != 'Completed' else 'Reviewed', 'Urgent' if i % 3 == 0 else 'Normal', test_id,
                    ),
                )
            else:
                cursor.execute(
                    '''
                    INSERT INTO lab_tests(
                        test_code, test_name, category_id, category, patient_id, patient_name, doctor_id, ordered_date,
                        test_date, status, test_type, flags, ai_analysis, confidence, report_content, result_summary,
                        remarks, cost, priority
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''',
                    (
                        code, test_names[(i - 1) % len(test_names)], cat_row['id'], cat_row['category_name'], patient_id,
                        patient_name, doctor_id, (today - timedelta(days=i)).isoformat(), (today - timedelta(days=i)).isoformat(),
                        status, test_names[(i - 1) % len(test_names)], 'Normal', 'Seed analysis', 88, 'Report text',
                        'Pending review' if status != 'Completed' else 'Reviewed', 'Seeded lab order', 650.0 + i * 90,
                        'Urgent' if i % 3 == 0 else 'Normal',
                    ),
                )
                test_id = cursor.lastrowid

            req_code = f'{doctor_code}-REQ-{i:03d}'
            req = cursor.execute('SELECT id FROM lab_test_requests WHERE test_id=?', (req_code,)).fetchone()
            workflow = ['Requested', 'Sample Collected', 'In Processing', 'Report Ready', 'Delivered'][i % 5]
            if req:
                cursor.execute(
                    '''
                    UPDATE lab_test_requests
                    SET legacy_test_id=?, patient_id=?, patient_name=?, doctor_id=?, doctor_name=?, department=?, test_type=?,
                        priority=?, requested_date=?, sample_status=?, processing_status=?, result_status=?, workflow_status=?, updated_at=?
                    WHERE id=?
                    ''',
                    (
                        test_id, patient_id, patient_name, doctor_id, doc_name, dep_name, test_names[(i - 1) % len(test_names)],
                        'Urgent' if i % 3 == 0 else 'Normal', (today - timedelta(days=i)).isoformat(),
                        'Collected' if workflow != 'Requested' else 'Pending',
                        'Processing' if workflow in ('In Processing', 'Report Ready', 'Delivered') else 'Pending',
                        'Ready' if workflow in ('Report Ready', 'Delivered') else 'Pending',
                        workflow, now.isoformat(sep=' '), req['id'],
                    ),
                )
            else:
                cursor.execute(
                    '''
                    INSERT INTO lab_test_requests(
                        test_id, legacy_test_id, patient_id, patient_name, doctor_id, doctor_name, department, test_type,
                        priority, requested_date, sample_status, processing_status, result_status, workflow_status,
                        requested_by, requested_by_role, requested_by_user_id, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Doctor', 'Doctor', ?, ?, ?)
                    ''',
                    (
                        req_code, test_id, patient_id, patient_name, doctor_id, doc_name, dep_name, test_names[(i - 1) % len(test_names)],
                        'Urgent' if i % 3 == 0 else 'Normal', (today - timedelta(days=i)).isoformat(),
                        'Collected' if workflow != 'Requested' else 'Pending',
                        'Processing' if workflow in ('In Processing', 'Report Ready', 'Delivered') else 'Pending',
                        'Ready' if workflow in ('Report Ready', 'Delivered') else 'Pending',
                        workflow,
                        cursor.execute('SELECT user_id FROM doctors WHERE id=?', (doctor_id,)).fetchone()['user_id'],
                        now.isoformat(sep=' '), now.isoformat(sep=' '),
                    ),
                )

            report_number = f'{doctor_code}-REP-{i:03d}'
            if not cursor.execute('SELECT 1 FROM lab_reports WHERE report_number=?', (report_number,)).fetchone():
                cursor.execute(
                    '''
                    INSERT INTO lab_reports(
                        report_number, lab_test_id, result_summary, remarks, report_content, test_values, generated_at,
                        report_status, reviewed_by_doctor, doctor_comment, uploaded_at, result_value, normal_range
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''',
                    (
                        report_number, test_id, f'{test_names[(i - 1) % len(test_names)]} summary', 'Seeded report',
                        'Structured report for doctor review', 'Parameter list', now.isoformat(sep=' '),
                        'ready' if i % 2 == 0 else 'processing', 1 if i % 2 == 0 else 0,
                        'Reviewed by doctor' if i % 2 == 0 else 'Awaiting review', now.isoformat(sep=' '), 'Normal', 'Normal',
                    ),
                )

    # Seed package catalog.
    packages = [
        ('PKG-FULL', 'Full Body Checkup', 'Comprehensive screening package', 30, ['CBC', 'Blood Sugar', 'Lipid Profile', 'Liver Function Test', 'Urine Routine']),
        ('PKG-DIA', 'Diabetes Package', 'Diabetes monitoring panel', 20, ['Blood Sugar', 'HbA1c', 'Urine Routine']),
        ('PKG-HEART', 'Heart Health Package', 'Cardiac risk assessment panel', 24, ['CBC', 'Lipid Profile', 'ECG']),
        ('PKG-LIVER', 'Liver Function Package', 'Liver focused panel', 18, ['Liver Function Test', 'CBC']),
        ('PKG-KIDNEY', 'Kidney Screening Package', 'Kidney health panel', 18, ['Creatinine', 'Urine Routine', 'Blood Sugar']),
    ]
    for code, name, desc, tat, tests in packages:
        row = cursor.execute('SELECT id FROM lab_packages WHERE package_code = ?', (code,)).fetchone()
        if row:
            cursor.execute('UPDATE lab_packages SET package_name=?, description=?, expected_tat_hours=?, is_active=1 WHERE id=?', (name, desc, tat, row['id']))
            pkg_id = row['id']
        else:
            cursor.execute('INSERT INTO lab_packages(package_code, package_name, description, expected_tat_hours, is_active) VALUES(?,?,?,?,1)', (code, name, desc, tat))
            pkg_id = cursor.lastrowid
        for t in tests:
            exists = cursor.execute('SELECT id FROM lab_package_items WHERE package_id=? AND test_name=?', (pkg_id, t)).fetchone()
            if not exists:
                cursor.execute('INSERT INTO lab_package_items(package_id, test_name, test_category, expected_tat_hours) VALUES(?,?,?,?)', (pkg_id, t, 'Package', tat))

    # Ensure report version examples exist for ready/delivered tests.
    ready_rows = cursor.execute(
        '''
        SELECT ltr.id, ltr.patient_id, ltr.doctor_id, ltr.test_type
        FROM lab_test_requests ltr
        WHERE ltr.workflow_status IN ('Report Ready', 'Delivered')
        ORDER BY ltr.id DESC
        LIMIT 5
        '''
    ).fetchall()
    for idx, rr in enumerate(ready_rows, start=1):
        rep = cursor.execute('SELECT id FROM reports WHERE lab_test_request_id = ? LIMIT 1', (rr['id'],)).fetchone()
        if rep:
            report_id = rep['id']
        else:
            cursor.execute(
                '''
                INSERT INTO reports(
                    patient_id, doctor_id, appointment_id, lab_test_request_id, report_title, department, title, report_type,
                    diagnosis, symptoms, medical_history, prescription, lab_results, doctor_notes, summary, detailed_content,
                    report_date, status, created_at, updated_at
                )
                VALUES (?, ?, NULL, ?, ?, ?, ?, 'Lab', ?, ?, ?, '-', ?, ?, ?, ?, ?, 'ready', ?, ?)
                ''',
                (
                    rr['patient_id'],
                    rr['doctor_id'],
                    rr['id'],
                    f"{rr['test_type']} Report",
                    'Diagnostics',
                    f"{rr['test_type']} Report",
                    f"{rr['test_type']} reviewed",
                    rr['test_type'],
                    'Historical lab context',
                    'Result correlated with clinical findings.',
                    'No additional clinician notes.',
                    'Auto report summary',
                    'Auto generated detailed report content',
                    today.isoformat(),
                    now.isoformat(sep=' '),
                    now.isoformat(sep=' '),
                ),
            )
            report_id = cursor.lastrowid
            cursor.execute('UPDATE lab_test_requests SET report_id = ? WHERE id = ?', (report_id, rr['id']))
        has_v = cursor.execute('SELECT COUNT(*) FROM lab_report_versions WHERE report_id = ?', (report_id,)).fetchone()[0]
        if has_v == 0:
            cursor.execute(
                '''
                INSERT INTO lab_report_versions(
                    version_id, report_id, lab_test_request_id, version_number, report_content, ai_summary,
                    follow_up_recommendation, change_reason, edited_by_role, created_at
                )
                VALUES (?, ?, ?, 1, ?, ?, ?, 'Initial version', 'System', ?)
                ''',
                (
                    f'VER-SEED-{report_id}', report_id, rr['id'],
                    f'Initial version for {rr["test_type"]}', 'Seed AI summary', 'Follow-up as advised', now.isoformat(sep=' '),
                ),
            )

    # Seed slots for upcoming 3 days.
    staff = cursor.execute('SELECT id FROM lab_staff ORDER BY id LIMIT 2').fetchall()
    slot_times = ['09:00', '09:30', '10:00', '10:30', '11:00', '11:30', '14:00', '14:30', '15:00', '15:30']
    for d in range(0, 3):
        sdate = (today + timedelta(days=d)).isoformat()
        for idx, tm in enumerate(slot_times, start=1):
            sid = f'SLOT-{sdate}-{tm.replace(":", "")}'
            if not cursor.execute('SELECT 1 FROM lab_slots WHERE slot_id = ?', (sid,)).fetchone():
                cursor.execute(
                    '''
                    INSERT INTO lab_slots(slot_id, slot_date, slot_time, lab_room, assigned_lab_staff_id, status, created_at)
                    VALUES(?,?,?,?,?,'available',?)
                    ''',
                    (sid, sdate, tm, 'LAB-COUNTER-1' if idx <= 5 else 'LAB-COUNTER-2', staff[idx % len(staff)]['id'] if staff else None, now.isoformat(sep=' ')),
                )

    # Seed report versions for traceability.
    report_rows = cursor.execute('SELECT id, lab_test_request_id, detailed_content FROM reports WHERE lab_test_request_id IS NOT NULL ORDER BY id DESC LIMIT 20').fetchall()
    for rep in report_rows:
        exists = cursor.execute('SELECT COUNT(*) FROM lab_report_versions WHERE report_id = ?', (rep['id'],)).fetchone()[0]
        if exists == 0:
            cursor.execute(
                '''
                INSERT INTO lab_report_versions(
                    version_id, report_id, lab_test_request_id, version_number, report_content, ai_summary,
                    follow_up_recommendation, change_reason, edited_by_user_id, edited_by_role, created_at
                )
                VALUES(?,?,?,?,?,?,?,?,?,?,?)
                ''',
                (
                    f'VER-{rep["id"]}-1', rep['id'], rep['lab_test_request_id'], 1, rep['detailed_content'],
                    'Baseline generated summary.', 'Follow-up as per clinical advice.', 'Initial generation', None, 'System', now.isoformat(sep=' '),
                ),
            )

    conn.commit()
    conn.close()


def ensure_default_login_users():
    conn = get_db_connection()
    cursor = conn.cursor()
    now_iso = datetime.now().isoformat(sep=' ')
    cursor.execute('UPDATE users SET role = ? WHERE role = ?', ('Administrator', 'Inventory Manager'))
    cursor.execute('UPDATE staff_members SET role = ? WHERE role = ?', ('Administrator', 'Inventory Manager'))
    cursor.execute('UPDATE users SET role = ? WHERE role = ?', ('Administrator', 'Receptionist'))
    cursor.execute('UPDATE staff_members SET role = ? WHERE role = ?', ('Administrator', 'Receptionist'))

    def get_or_create_user(username, password, email, role, full_name, contact):
        row = cursor.execute('SELECT id FROM users WHERE username = ?', (username,)).fetchone()
        if row:
            cursor.execute(
                '''
                UPDATE users
                SET password = ?, email = ?, role = ?, full_name = ?, contact = ?, is_active = 1, last_active = ?
                WHERE id = ?
                ''',
                (password, email, role, full_name, contact, now_iso, row['id']),
            )
            return row['id']
        cursor.execute(
            '''
            INSERT INTO users(username, password, email, role, full_name, contact, is_active, last_active)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?)
            ''',
            (username, password, email, role, full_name, contact, now_iso),
        )
        return cursor.lastrowid

    def get_or_create_department(code, name, floor='1st Floor', extension='100', description=''):
        row = cursor.execute('SELECT id FROM departments WHERE lower(name) = ?', (name.lower(),)).fetchone()
        if row:
            cursor.execute(
                'UPDATE departments SET department_code = ?, floor = ?, extension = ?, description = ? WHERE id = ?',
                (code, floor, extension, description or f'{name} department', row['id']),
            )
            return row['id']
        cursor.execute(
            'INSERT INTO departments(department_code, name, floor, extension, description) VALUES (?, ?, ?, ?, ?)',
            (code, name, floor, extension, description or f'{name} department'),
        )
        return cursor.lastrowid

    def get_or_create_doctor(
        user_id,
        doctor_code,
        full_name,
        dep_row,
        phone,
        email,
        shift_start='09:00',
        shift_end='15:00',
    ):
        row = cursor.execute('SELECT id FROM doctors WHERE user_id = ? OR doctor_id = ?', (user_id, doctor_code)).fetchone()
        next_id = cursor.execute('SELECT COALESCE(MAX(id), 0) + 1 FROM doctors').fetchone()[0]
        safe_room = f'{dep_row["extension"]}-D'
        if row:
            cursor.execute(
                '''
                UPDATE doctors
                SET doctor_id = ?, name = ?, full_name = ?, gender = ?, age = ?, specialization = ?, qualification = ?,
                    years_of_experience = ?, phone = ?, email = ?, consultation_fee = ?, shift_start = ?, shift_end = ?,
                    availability_status = ?, room_number = ?, department_id = ?, department = ?, schedule = ?,
                    license_number = ?, user_id = ?
                WHERE id = ?
                ''',
                (
                    doctor_code,
                    full_name,
                    full_name,
                    'Male',
                    38,
                    dep_row['name'],
                    'MBBS, MD',
                    10,
                    phone,
                    email,
                    650.0,
                    shift_start,
                    shift_end,
                    'Available',
                    safe_room,
                    dep_row['id'],
                    dep_row['name'],
                    f'{shift_start}-{shift_end}',
                    f'IMC-{50000 + next_id}',
                    user_id,
                    row['id'],
                ),
            )
            return row['id']

        cursor.execute(
            '''
            INSERT INTO doctors(
                doctor_id, name, full_name, gender, age, specialization, qualification,
                years_of_experience, phone, email, consultation_fee, shift_start, shift_end,
                availability_status, room_number, department_id, department, schedule, license_number, user_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (
                doctor_code,
                full_name,
                full_name,
                'Male',
                38,
                dep_row['name'],
                'MBBS, MD',
                10,
                phone,
                email,
                650.0,
                shift_start,
                shift_end,
                'Available',
                safe_room,
                dep_row['id'],
                dep_row['name'],
                f'{shift_start}-{shift_end}',
                f'IMC-{50000 + next_id}',
                user_id,
            ),
        )
        return cursor.lastrowid

    def pick_unique_seed_appointment_id(seed_id):
        row = cursor.execute('SELECT id FROM appointments WHERE appointment_id = ?', (seed_id,)).fetchone()
        if not row:
            return seed_id
        suffix = 1
        while True:
            alt = f'{seed_id}-{suffix}'
            row = cursor.execute('SELECT id FROM appointments WHERE appointment_id = ?', (alt,)).fetchone()
            if not row:
                return alt
            suffix += 1

    def get_or_create_appointment(seed_id, patient_id, patient_name, doctor_id, doctor_name, dep_id, dep_name, appt_date, appt_time, reason, note):
        # First, resolve by unique appointment slot to avoid duplicate-seed collisions.
        slot_row = cursor.execute(
            '''
            SELECT id FROM appointments
            WHERE doctor_id = ? AND appointment_date = ? AND appointment_time = ?
            ''',
            (doctor_id, appt_date, appt_time),
        ).fetchone()
        if slot_row:
            cursor.execute(
                '''
                UPDATE appointments
                SET appointment_id = COALESCE(appointment_id, ?),
                    patient_id = ?, patient_name = ?, doctor_name = ?, department_id = ?, department = ?,
                    status = 'Booked', visit_type = 'Follow-up', reason_for_visit = ?, notes = ?,
                    booking_source = 'Patient Chatbot', ai_insight = ?, created_at = ?
                WHERE id = ?
                ''',
                (
                    seed_id,
                    patient_id,
                    patient_name,
                    doctor_name,
                    dep_id,
                    dep_name,
                    reason,
                    note,
                    note,
                    now_iso,
                    slot_row['id'],
                ),
            )
            return slot_row['id']

        row = cursor.execute('SELECT id FROM appointments WHERE appointment_id = ?', (seed_id,)).fetchone()
        next_token = cursor.execute(
            'SELECT COALESCE(MAX(token_number), 0) + 1 FROM appointments WHERE doctor_id = ? AND appointment_date = ?',
            (doctor_id, appt_date),
        ).fetchone()[0]
        if row:
            cursor.execute(
                '''
                UPDATE appointments
                SET patient_id = ?, patient_name = ?, doctor_id = ?, doctor_name = ?, department_id = ?, department = ?,
                    appointment_date = ?, appointment_time = ?, status = 'Booked', visit_type = 'Follow-up',
                    reason_for_visit = ?, notes = ?, booking_source = 'Patient Chatbot', ai_insight = ?, created_at = ?
                WHERE id = ?
                ''',
                (
                    patient_id, patient_name, doctor_id, doctor_name, dep_id, dep_name,
                    appt_date, appt_time, reason, note, note, now_iso, row['id'],
                ),
            )
            return row['id']

        cursor.execute(
            '''
            INSERT INTO appointments(
                appointment_id, patient_id, patient_name, doctor_id, doctor_name, department_id,
                department, appointment_date, appointment_time, token_number, status, visit_type,
                reason_for_visit, notes, booking_source, ai_insight, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Booked', 'Follow-up', ?, ?, 'Patient Chatbot', ?, ?)
            ''',
            (
                pick_unique_seed_appointment_id(seed_id),
                patient_id,
                patient_name,
                doctor_id,
                doctor_name,
                dep_id,
                dep_name,
                appt_date,
                appt_time,
                next_token,
                reason,
                note,
                note,
                now_iso,
            ),
        )
        return cursor.lastrowid

    admin_user_id = get_or_create_user(
        'admin',
        'admin123',
        'admin@medicore.demo',
        'Administrator',
        'System Administrator',
        '9100000001',
    )
    _ = admin_user_id

    gm_id = get_or_create_department('DEP-GM', 'General Medicine', '1st Floor', '101', 'General medicine department')
    dept = cursor.execute('SELECT id, name, extension FROM departments WHERE id = ?', (gm_id,)).fetchone()
    doctor_user_id = get_or_create_user(
        'doctor1',
        'doctor123',
        'doctor1@medicore.demo',
        'Doctor',
        'Dr. Ravi Sharma',
        '9411000001',
    )
    default_doctor_id = get_or_create_doctor(
        user_id=doctor_user_id,
        doctor_code='DOCDEMO001',
        full_name='Dr. Ravi Sharma',
        dep_row=dept,
        phone='9411000001',
        email='doctor1@medicore.demo',
    )
    # Cleanup legacy placeholder seed names if they already exist in old databases.
    cursor.execute(
        "UPDATE users SET full_name = 'Dr. Ravi Sharma' WHERE id = ? AND lower(trim(full_name)) = 'dr. default doctor'",
        (doctor_user_id,),
    )
    cursor.execute(
        "UPDATE doctors SET full_name = 'Dr. Ravi Sharma', name = 'Dr. Ravi Sharma' WHERE user_id = ? AND lower(trim(full_name)) = 'dr. default doctor'",
        (doctor_user_id,),
    )

    demo_patient_specs = [
        ('patient1', 'Thangam Nair', 'Dermatology', 'Skin disease (chronic dermatitis)', 'Itchy skin rash and redness', 'Chronic dermatitis / skin allergy', 'Pollen allergy'),
        ('patient2', 'Arjun Mehta', 'Cardiology', 'Heart disease (stable angina)', 'Intermittent chest discomfort on exertion', 'Stable angina with dyslipidemia', 'No known allergies'),
        ('patient3', 'Nisha Reddy', 'General Medicine', 'Diabetes type 2', 'Frequent urination and fatigue', 'Type 2 diabetes mellitus', 'No known allergies'),
        ('patient4', 'Raghav Sharma', 'Cardiology', 'Hypertension', 'Occasional headache and high BP readings', 'Essential hypertension', 'No known allergies'),
        ('patient5', 'Farah Khan', 'Pulmonology', 'Asthma', 'Wheezing and breathlessness at night', 'Allergic bronchial asthma', 'Dust allergy'),
        ('patient6', 'Priya Iyer', 'Gynecology', 'Thyroid disorder', 'Weight fluctuation and lethargy', 'Hypothyroidism', 'No known allergies'),
        ('patient7', 'Vikram Das', 'Orthopedics', 'Arthritis / chronic joint pain', 'Morning stiffness and knee pain', 'Early osteoarthritis', 'No known allergies'),
        ('patient8', 'Neha Banerjee', 'Neurology', 'Migraine / neurological issue', 'Severe unilateral headache with aura', 'Chronic migraine disorder', 'No known allergies'),
        ('patient9', 'Kunal Verma', 'ENT', 'ENT-related infection', 'Sinus congestion and throat pain', 'Recurrent sinusitis', 'Pollen allergy'),
        ('patient10', 'Sana Ali', 'General Medicine', 'General fever / infection case', 'Fever with body ache and cough', 'Acute viral febrile illness', 'No known allergies'),
    ]

    for index, spec in enumerate(demo_patient_specs, start=1):
        username, full_name, department_name, disease_condition, symptoms, diagnosis, allergies = spec
        email = f'{username}@medicore.demo'
        phone = f'9512{index:06d}'
        emergency_phone = f'9612{index:06d}'
        dept = cursor.execute('SELECT id, name FROM departments WHERE name = ?', (department_name,)).fetchone()
        doctor_row = cursor.execute(
            'SELECT id, full_name FROM doctors WHERE department = ? ORDER BY availability_status DESC, id LIMIT 1',
            (department_name,),
        ).fetchone()
        if not dept or not doctor_row:
            continue

        user_id = get_or_create_user(username, 'patient123', email, 'Patient', full_name, phone)

        dob = (datetime.now().date() - timedelta(days=(24 + index * 3) * 365)).isoformat()
        patient_row = cursor.execute('SELECT id FROM patients WHERE user_id = ?', (user_id,)).fetchone()
        if patient_row:
            patient_id = patient_row['id']
            cursor.execute(
                '''
                UPDATE patients
                SET patient_id = ?, name = ?, full_name = ?, age = ?, gender = ?, blood_group = ?,
                    contact = ?, phone = ?, email = ?, address = ?, city = ?,
                    emergency_contact_name = ?, emergency_contact_phone = ?, date_of_birth = ?,
                    registration_date = ?, symptoms = ?, diagnosis_summary = ?,
                    chronic_conditions = ?, disease_condition = ?, allergies = ?,
                    assigned_doctor_id = ?, assigned_department_id = ?, department = ?, status = 'follow-up'
                WHERE id = ?
                ''',
                (
                    f'PATDEMO{index:03d}',
                    full_name,
                    full_name,
                    24 + index * 3,
                    'Female' if index % 2 == 0 else 'Male',
                    ['O+', 'A+', 'B+', 'AB+', 'O-'][index % 5],
                    phone,
                    phone,
                    email,
                    f'{10 + index}, Wellness Avenue, Sector {index}',
                    ['Mumbai', 'Delhi', 'Bengaluru', 'Chennai', 'Pune'][index % 5],
                    f'{full_name.split()[0]} Relative',
                    emergency_phone,
                    dob,
                    datetime.now().date().isoformat(),
                    symptoms,
                    diagnosis,
                    disease_condition,
                    disease_condition,
                    allergies,
                    doctor_row['id'],
                    dept['id'],
                    dept['name'],
                    patient_id,
                ),
            )
        else:
            cursor.execute(
                '''
                INSERT INTO patients(
                    patient_id, name, full_name, age, gender, blood_group, contact, phone, email,
                    address, city, emergency_contact_name, emergency_contact_phone, date_of_birth,
                    registration_date, symptoms, diagnosis_summary, chronic_conditions, disease_condition, allergies,
                    assigned_doctor_id, assigned_department_id, department, status, user_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'follow-up', ?)
                ''',
                (
                    f'PATDEMO{index:03d}',
                    full_name,
                    full_name,
                    24 + index * 3,
                    'Female' if index % 2 == 0 else 'Male',
                    ['O+', 'A+', 'B+', 'AB+', 'O-'][index % 5],
                    phone,
                    phone,
                    email,
                    f'{10 + index}, Wellness Avenue, Sector {index}',
                    ['Mumbai', 'Delhi', 'Bengaluru', 'Chennai', 'Pune'][index % 5],
                    f'{full_name.split()[0]} Relative',
                    emergency_phone,
                    dob,
                    datetime.now().date().isoformat(),
                    symptoms,
                    diagnosis,
                    disease_condition,
                    disease_condition,
                    allergies,
                    doctor_row['id'],
                    dept['id'],
                    dept['name'],
                    user_id,
                ),
            )
            patient_id = cursor.lastrowid

        appointment_id = get_or_create_appointment(
            seed_id=f'APTD{index:04d}',
            patient_id=patient_id,
            patient_name=full_name,
            doctor_id=doctor_row['id'],
            doctor_name=doctor_row['full_name'],
            dep_id=dept['id'],
            dep_name=dept['name'],
            appt_date=(datetime.now().date() + timedelta(days=index)).isoformat(),
            appt_time='10:30',
            reason=symptoms,
            note=f'Auto-seeded detailed case for {username}',
        )

        has_record = cursor.execute(
            'SELECT id FROM medical_records WHERE patient_id = ? ORDER BY id LIMIT 1',
            (patient_id,),
        ).fetchone()
        if not has_record:
            cursor.execute(
                '''
                INSERT INTO medical_records(
                    patient_id, family_member_id, appointment_id, doctor_id, department_id, record_date,
                    diagnosis, doctor_notes, allergies, treatment_history, report_reference, created_at
                )
                VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    patient_id,
                    appointment_id,
                    doctor_row['id'],
                    dept['id'],
                    datetime.now().date().isoformat(),
                    diagnosis,
                    f'Clinical assessment indicates {disease_condition.lower()}.',
                    allergies,
                    'Medication started with follow-up recommendations.',
                    f'DEMO-{username.upper()}',
                    datetime.now().isoformat(sep=' '),
                ),
            )

        has_rx = cursor.execute(
            'SELECT id FROM prescriptions WHERE patient_id = ? ORDER BY id LIMIT 1',
            (patient_id,),
        ).fetchone()
        if not has_rx:
            cursor.execute(
                '''
                INSERT INTO prescriptions(
                    patient_id, family_member_id, doctor_id, appointment_id, medicine_name, dosage, schedule,
                    duration_days, instructions, refill_required, status, start_date, end_date, created_at
                )
                VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)
                ''',
                (
                    patient_id,
                    doctor_row['id'],
                    appointment_id,
                    'Hydrocortisone Cream 1%' if index == 1 else 'Standard Prescription Pack',
                    'Apply twice daily' if index == 1 else '1 tablet',
                    'Morning and Night',
                    10,
                    'Use after cleaning affected area.' if index == 1 else 'Take after food.',
                    1,
                    datetime.now().date().isoformat(),
                    (datetime.now().date() + timedelta(days=10)).isoformat(),
                    datetime.now().isoformat(sep=' '),
                ),
            )

        has_notification = cursor.execute(
            'SELECT id FROM notifications WHERE patient_id = ? ORDER BY id LIMIT 1',
            (patient_id,),
        ).fetchone()
        if not has_notification:
            cursor.execute(
                '''
                INSERT INTO notifications(patient_id, family_member_id, category, title, message, is_read, created_at)
                VALUES (?, NULL, 'appointment', 'Profile synced', ?, 0, ?)
                ''',
                (
                    patient_id,
                    f'{full_name}, your record is ready with {disease_condition.lower()} details.',
                    datetime.now().isoformat(sep=' '),
                ),
            )

        report_title = 'Skin Examination Report' if index == 1 else f'{dept["name"]} Follow-up Report'
        has_report = cursor.execute(
            'SELECT id FROM reports WHERE patient_id = ? AND title = ?',
            (patient_id, report_title),
        ).fetchone()
        if not has_report:
            detailed = (
                f"Chief Complaint: {symptoms}\n\n"
                f"Disease Condition: {disease_condition}\n\n"
                f"Diagnosis: {diagnosis}\n\n"
                "Prescription Plan:\n"
                "- Continue medication as advised.\n"
                "- Maintain hydration and symptom diary.\n\n"
                "Doctor Notes:\n"
                "- Monitor progression and review after one week.\n"
                "- Escalate care if symptoms worsen.\n\n"
                "Follow-up:\n"
                "- Next review in 7 days.\n"
            )
            if index == 1:
                detailed += "\nDetailed Dermatology Notes:\n" + "\n".join(
                    [f"- Skin response checkpoint {n+1}: erythema trend monitored." for n in range(160)]
                )
            cursor.execute(
                '''
                INSERT INTO reports(
                    patient_id, doctor_id, appointment_id, report_title, department, title, report_type, diagnosis,
                    symptoms, medical_history, prescription, lab_results, doctor_notes, summary, detailed_content,
                    file_path, report_date, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, 'ready', ?, ?)
                ''',
                (
                    patient_id,
                    doctor_row['id'],
                    appointment_id,
                    report_title,
                    dept['name'],
                    report_title,
                    dept['name'],
                    diagnosis,
                    symptoms,
                    disease_condition,
                    'Hydrocortisone topical application for 10 days.' if index == 1 else 'Standard supportive medication plan.',
                    'Lab correlation advised with dermatology panel.' if index == 1 else 'Routine lab review advised.',
                    'Continue hydration and avoid known triggers.',
                    f'{disease_condition} - stable with treatment plan.',
                    detailed,
                    datetime.now().date().isoformat(),
                    datetime.now().isoformat(sep=' '),
                    datetime.now().isoformat(sep=' '),
                ),
            )

    lab_user_id = get_or_create_user(
        'lab1',
        'lab123',
        'lab1@medicore.demo',
        'Lab',
        'Default Lab Staff',
        '9201000001',
    )
    lab_staff_row = cursor.execute('SELECT id FROM lab_staff WHERE user_id = ?', (lab_user_id,)).fetchone()
    if lab_staff_row:
        cursor.execute(
            '''
            UPDATE lab_staff
            SET full_name = ?, phone = ?, email = ?, qualification = ?, shift_start = ?, shift_end = ?
            WHERE id = ?
            ''',
            ('Default Lab Staff', '9201000001', 'lab1@medicore.demo', 'B.Sc MLT', '09:00', '17:00', lab_staff_row['id']),
        )
    else:
        next_id = cursor.execute('SELECT COALESCE(MAX(id), 0) + 1 FROM lab_staff').fetchone()[0]
        cursor.execute(
            '''
            INSERT INTO lab_staff(staff_code, full_name, phone, email, qualification, shift_start, shift_end, user_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (f'LAB{next_id:03d}', 'Default Lab Staff', '9201000001', 'lab1@medicore.demo', 'B.Sc MLT', '09:00', '17:00', lab_user_id),
        )

    conn.commit()
    conn.close()


if __name__ == '__main__':
    initialize_database(force_reset=True)
    seed_sample_data(force_reset=True)
    ensure_default_login_users()
    print('Realistic hospital database initialized successfully.')
