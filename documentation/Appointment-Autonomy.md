# Appointment Agent operations and verification

## Start the shared service

In PowerShell, from the existing Windows account, restart the Flask service during a maintenance window. Stop earlier server processes using this database before switching versions. The first import of the updated Flask app installs the migration. The standard launch also starts monitoring.

```powershell
Set-Location C:\Users\Dell\Desktop\Agent_AI_HSAS
.\myenvai\Scripts\python.exe app.py
```

Open http://127.0.0.1:5000/login or use the existing HTTPS tunnel. The phone opens the same hosted templates. Keep the server running when closing either client. Restart the app or refresh the browser to load the updated profile scripts. The APK alone cannot upgrade the host. The scheduler operates while the server process runs. There is no new Windows startup service.

For a WSGI deployment, run a supervised worker with the same working directory and environment as Flask. Use the following command in a separate terminal. With the standard app.py launch this second command is unnecessary. Set `$env:HSAS_SCHEDULER='0'` before launching app.py if using only the separate worker. This switch leaves migrations and explicitly requested actions enabled.

```powershell
.\myenvai\Scripts\python.exe -m agents.appointment_ops
```

A SQLite leader lease lasts 30 seconds and renews at most 10 seconds apart during idle polling. A second process waits for lease expiry. The scan clock and transactions guard against duplicate work during failover. The development reloader is disabled for app.py. Monitoring does not depend on browser refresh, a chat session or a login.

## Operational policy

All new standing permissions default off, except in-app reminders. In the patient dashboard expand **My Profile Snapshot → Appointment preferences and automatic booking**. Blank selections allow any eligible choice. Selected doctor, department, days and start-time range are strict filters. Save changes explicitly. Deselecting the waiting-list permission withdraws active entries. Changing consent affects subsequent decisions and leaves already committed bookings intact. A review outcome requires staff attention. An authorization change does not replay closed events.

Type **automatically book Cardiology tomorrow** for an explicit one-time delegation or **book an appointment in Cardiology tomorrow** with standing selection enabled. The bounded grammar accepts a department, matching specialization or supported symptom phrase and optionally today, tomorrow or DD/MM/YYYY. A delegated request with no day searches the configured horizon. The existing interactive booking flow remains available for other requests. Use the existing patient form for a specific slot. No inferred clinical urgency, diagnosis or prescription authorizes a booking.

Doctors can use **Consultation Update → Appointment Agent requests**. Select the instruction and enter the numeric database ID indicated by the field. Mark arrival, start or completion, or verify absence only when the doctor is ready. A follow-up date on a completed doctor consultation is an instruction for that date. A report review requires a released report and an explicit request by the responsible doctor. For an urgent consultation, enter the consultation ID and requested department. The search is limited to the next 24 hours. Urgent scheduling does not dispatch emergency assistance. For inpatient work use the admitted flow entry ID and department. An optional equipment item ID prompts an advisory Inventory Agent check. Stock is never issued by scheduling.

Administrators can use **Appointment Agent** and **Demand forecast** in the original admin chat, and inspect recent detailed activity through the authenticated activity endpoint. Useful questions include “What actions did the Appointment Agent perform today?”, “Show automatically rescheduled appointments”, “Show automatically allocated doctors”, “Show today's waiting-list allocations”, “Show missed appointments”, “Show appointment conflicts”, “Show doctor workload”, “Show upcoming appointment reminders”, “Why was this doctor selected?”, “Why was my appointment rescheduled?”, “Show my automatic appointment preferences”, “Show appointment demand predictions” and “Show agent execution history”. Results are scoped by role. Explanations list matching decisions. Use the visit column to identify a particular booking.

| Setting | Default | Meaning |
| --- | --- | --- |
| HSAS_SCAN_SECONDS | 60 | Minimum interval between scans, minimum 5 seconds |
| HSAS_RETRY_SECONDS | 300 | Delay after a failed attempt, four attempts before escalation |
| HSAS_DAILY_CAPACITY | 17 | Maximum visits per doctor per calendar day, lower roster limits prevail |
| HSAS_SLOT_MINUTES | 30 | Fallback interval when the weekday roster has no configured duration |
| HSAS_GRACE_MINUTES | 20 | Time before attendance review |
| HSAS_LOOKAHEAD | 14 | Maximum days ahead for an undated routine request |
| HSAS_DELAY_WEIGHT_MINUTES | 60 | Delay in minutes equivalent to one unit of workload ratio |

New scheduling uses Asia/Kolkata. Keep the host timezone set to India for legacy routes that use local time. User-facing dates and times use DD/MM/YYYY and AM/PM. Machine values and native date/time fields use ISO values. The scheduler does not edit shifts or staffing. Shift hours authorize regular intervals. Explicit unavailable slots block scheduling, and slots marked Urgent are excluded from routine selection. Additional weekday rows restrict the main shift. A confirmed absence plus readiness, elapsed grace, no active delay, no check-in and no linked consultation are required for a no-show. Missing information retains the visit for review. Existing delayed consultations need staff progress updates. A missed visit can have at most one automatic replacement.

## Implementation and data

The shared patient, clinician and scheduling APIs retain the existing session or bearer-token checks. All new paths start with `/api/appointments/agent/`.

| Operation | Role and data |
| --- | --- |
| GET or PUT preferences | Patient. Fields are department_id, doctor_id, days (Monday 1 to Sunday 7), start, end, select_doctor, reassign, reschedule, waitlist, missed, followup, urgent, inpatient and reminders. Use JSON booleans. |
| POST request | Patient. Send department ID as department, optionally doctor, specialty, day, time, flexible, delegate and key. Reuse the same key for retries. An exact time is binding unless flexible is true. |
| POST or DELETE waitlist | Patient. POST takes department, first_day and last_day. DELETE withdraws active entries. |
| GET or POST clinical | Doctor. POST takes kind and record, with department for urgent and inpatient requests and optional item for inpatient. Kinds are present, started, finished, absent-ready, priority, urgent, diagnostic and inpatient. Repeat the same clinical source request to retrieve its event state and reference. |
| GET activity | Administrator. Latest 150 decision rows with event correlation, outcomes, recipients counted, retries and error category. |

The event worker senses appointment and roster changes, checks attendance and consent, ranks eligible candidates, executes one plan in a transaction, verifies the reservation and commits receipts, decisions, notifications and revision updates. Failures roll back to a savepoint before scheduling another attempt. Review and terminal failures are retained. Check appointment_events for failed or review rows and appointment_clock for the latest scan summary. Resolve issues through existing clinical and admin workflows. Never edit the database to bypass authorization.

Selection favors preserving an authorized original time, then earliest day, continuity, normalized load including observed delay, and earlier time. Urgent requests favor the earliest eligible time. Released slots are offered by recorded clinician priority, then waiting time and row ID. The daily forecast uses up to 84 days of observed appointment dates and compares the mean for the next weekday against estimated roster capacity. At least 20 records and three observed matching weekdays are required. Confidence is a descriptive heuristic based on sample count and dispersion. Forecasts inform staffing review. They do not automatically revise approved employment schedules.

The new SQLite tables are appointment_preferences, appointment_events, appointment_decisions, appointment_waitlist, appointment_tracking, appointment_links, appointment_predictions and appointment_clock. The original appointments table had an unconditional doctor/date/time uniqueness rule that also held cancelled slots. The migration copies the table within a locked transaction, checks preserved rows, restores existing explicit indexes and triggers, replaces that rule with a partial unique index and checks for new foreign key errors. It retains historical rows and IDs. All appointment writers must use the updated get_db_connection so SQLite can call the scheduling validator. Never run the database seed/reset script to deploy this update.

The Diagnostic and Patient Flow adapters publish minimum-ID requests. The appointment_links table returns the source record, booked visit and latest status. Ward coordination uses the existing flow alerts and administrator notifications. Inventory receives just the item and date. Gemini can classify report keywords when configured. The planner and booking rules are deterministic. No model can issue SQL, create a clinical request or grant consent.

## Reproduce the tests

Run the two Python suites in separate processes. The new suite reads table definitions only and creates disposable synthetic databases. The existing web suite uses the project's isolated in-memory copy with external messaging and Gemini disabled. The injected RuntimeError and ValueError warnings in tests 16 and 28 are intentional recovery checks.

```powershell
.\myenvai\Scripts\python.exe test_autonomy.py -v
.\myenvai\Scripts\python.exe test_platform.py -v
Set-Location mobile_app
npm.cmd ci
node --test tests/workspace.test.cjs
$env:HSAS_PAGES='patient,doctor,admin,appointment'
node --test tests/responsive.test.cjs
Remove-Item Env:HSAS_PAGES
npm.cmd run sync -- android
Set-Location android
.\gradlew.bat assembleDebug
```

### Demonstrate each scenario safely

From the root run `.\myenvai\Scripts\python.exe -m unittest -v test_autonomy.Hospital.test03_waitlist_without_chat`. Replace the last component with any test below. Each scenario uses synthetic records and asserts actual database effects. Monitoring time is advanced in the tests so a 24-hour wait is unnecessary.

| Test method | Trigger and observable result |
| --- | --- |
| test01_allocate | Delegate Cardiology selection. Verify doctor, rationale and both notifications. |
| test02_leave | Put the assigned doctor on leave. Observe the authorized same-time transfer. |
| test03_waitlist_without_chat | Cancel a reservation. Run a worker cycle with no chat or browser. Verify only the opted-in priority patient takes the original slot. |
| test04_workload | Give one doctor a visit. Check selection of the other doctor and rejection at capacity. |
| test05_reminders | Cross both reminder windows repeatedly. Exactly two notifications remain. |
| test06_missed | Record verified absence and advance past grace. Verify the no-show and one replacement, including the repeat limit. |
| test07_concurrent | Race two clients. One commits, the other enters review. Verify patient overlap protection and flexible fallback. |
| test08_followup | Insert a completed consultation with a follow-up date. Inspect the linked appointment. |
| test09_urgent | Mark a slot urgent. Verify routine exclusion and clinician-authorized allocation. |
| test10_delay | Leave a consultation in progress. Verify an estimate and no mistaken no-show. |
| test11_diagnostic | Release a report. Verify no booking until a clinician requests review. Submit twice and check one receipt. |
| test12_forecast | Seed 25 historical visits. Inspect the recorded forecast evidence. |
| test13_expiry | Advance beyond an available slot. Verify expiry and suppression of insufficient-data forecasts. |
| test14_night | Use a shift spanning midnight. Inspect admission of an overnight slot, boundary rejection and shift logs. |
| test15_inpatient | Request a consultation for an admitted patient. Inspect the linked booking and ward alert. |

### Executed results

- 30 of 30 autonomy tests passed. Additional cases cover persisted restart across separate Python processes, duplicate requests, rollback, retry exhaustion, revoked consent, unavailable staff, opt-out, session and bearer data sharing, cross-patient isolation, equipment coordination, direct writer protection, check-in, silence, leader takeover, urgency without consent and strict preferences.
- 15 of 15 existing integration tests passed. The original chatbot booking, reschedule, cancellation and conflict workflow passed alongside role, session, diagnostic, prescription, inventory and flow checks.
- The Chrome workflow suite passed. This included toggling consent on a phone-sized page and reading it on desktop, opening the inpatient doctor controls, role login and chatbot tables, chatbot booking visible on desktop, logout and bidirectional inventory synchronization.
- [104 viewport checks](responsive/appointment-agent/after/measurements.json) passed across the four changed pages at the 13 original widths in portrait and landscape. Maximum measured page overflow was zero.
- An isolated copy of the hospital database completed a monitoring cycle with seven unavailable appointments escalated, one reminder and one daily analysis, with zero foreign-key violations. A table-by-table comparison found no live row differences against the backup during verification. The live worker was not launched during testing.

### Android verification

The existing plain www launcher requires no bundler. npm ci installed 100 locked packages. Capacitor sync succeeded. A forced Gradle assembleDebug rebuild executed 168 tasks successfully. [APK](../mobile_app/android/app/build/outputs/apk/debug/app-debug.apk) modified 24/12/2026 09:32:02 PM local, 4,122,599 bytes, version 1.2 code 3, package org.hsas.medicore. APK archive integrity, signing certificate and all three launcher assets were verified. SHA-256 is d4c6b9a184bf4a25bd24f8714645ae66f7dace9e2555d19612a54768ef2c0745. The prior debug certificate and app ID are unchanged.

### Changed files and remaining checks

- Added agents/appointment_policy.py, agents/appointment_ops.py, agents/appointment_ops.sql, services/appointment_api.py, test_autonomy.py and this guide.
- Updated app.py, database/db_setup.py, agents/appointment_agent.py, agents/diagnostic_agent.py, agents/patient_flow_agent.py, agents/inventory_agent.py, services/admin_service.py, static/hsas-display.js, templates/dashboard.html, templates/doctor.html, templates/admin.html, templates/appointment.html, mobile_app/tests/workspace.test.cjs and .gitignore.
- Generated the Android debug APK and local evidence under documentation/responsive/appointment-agent. Keep screenshots and [the pre-change archive](../HSAS-before-autonomy.zip) private. The archive has 424 checked entries including a consistent SQLite snapshot, prior archives, source, documents and the previous APK. It excludes reproducible installed environments, caches and build intermediates.
- No physical Android or emulator run, external Gemini call, native push delivery, production load test or overnight deployment was verified. Notifications are stored in-app and require a linked account to be seen. Check the POCO device, actual rosters, account links and policy defaults before operational use. If reviewing a rejected request, obtain the appropriate authorizations and verify the current booking before taking manual action. Forecast accuracy needs prospective validation.

