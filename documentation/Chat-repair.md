# Chat and scheduling repair

## Operational status

A single repaired instance was started on 24/12/2026 at 10:05 PM IST. The login page returned HTTP 200, the updated widget was served and another launch was refused before scheduler startup. Both the leader lease and scan deadline advanced. Reopen the phone app or refresh the website and sign in again. The existing tunnel continues to target port 5000. No booking was made on behalf of a real patient.

For a subsequent startup, use one PowerShell window from the project root.

```powershell
Set-Location C:\Users\Dell\Desktop\Agent_AI_HSAS
.\myenvai\Scripts\python.exe app.py
```

If the port is in use, check the running instance first. The hidden launcher used for this restart writes logs to `%LOCALAPPDATA%\HSAS`. Use `Get-NetTCPConnection -State Listen -LocalPort 5000` to identify the current listener before restarting it. A duplicate launch is intentionally rejected. The app.py entry point starts the existing worker. Other deployment options and scheduling rules are in [Appointment-Autonomy.md](Appointment-Autonomy.md).

## Root causes and evidence

**Typing.** At 1366 × 768 the patient assistant is sticky. A 5rem bottom scroll-padding value on the root placed the caret inside the browser's reserved area. Chromium tried to expose it on every edit. The scroll Y values for an initial position followed by y, e and s were 300, 314, 328 and 342. Setting the input's scroll margin to zero alone produced the same movement. Removing the root bottom padding gave 300, 300, 300 and 300. The header keeps its top scroll allowance. Floating chats temporarily contain background scroll and restore position on close. Keyboard resizing uses the visible viewport and the existing Android frame. The shared widget has one submission path, guards composition and repeat events, preserves new text typed during a request and supplies a retry key.

**Confirmation.** Two project app.py processes were listening on 127.0.0.1 port 5000. They started at 08:53 PM and 09:38 PM, on either side of the 09:21 PM SQLite connection update. The upgraded database's appointment trigger calls hsas_valid, which is registered per connection. The legacy connection did not have it. The earlier HTTP 500 filter hid the SQLite exception.

On a private in-memory copy, the sequence book appointment → ENT → 3 → 1 displayed the requested Dr. Sneha Sharma confirmation for 25/12/2026 at 10:00 AM. With the old connection initialization, yes raised “no such function: hsas_valid” and returned the exact generic 500 response. With registration enabled, the same sequence returned HTTP 200 and a committed visit. This reproduces the failure mechanism. A historical traceback from the user's original phone request was unavailable. Both old listeners were replaced after verifying their project paths and checking for active requests. Windows now reserves the port exclusively before migration.

## Behavior

- Patient chat and patient requests to the shared role-chat endpoint use the same booking adapter. Guided choices live in SQLite `appointment_dialogs`, keyed by authenticated session digest and patient ID, with a 15-minute expiry. Logout invalidates the session. Confirmation checks the selected slot ID, doctor, time, active patient and preferences again. A mismatched confirmation token is rejected.
- Specific instructions use the shared scheduling planner. Try “Book an appointment with Dr. Sneha Sharma tomorrow at 10 AM”, “Book a cardiology appointment tomorrow morning with any available doctor”, “Reschedule my cardiology appointment to tomorrow afternoon” or “Cancel my appointment with Dr. Sneha Sharma tomorrow” in a test account. These are real actions. Use a test database for demonstrations.
- The planner honors permission limits. Unavailable requested times can produce an alternative without booking it. Multiple matching visits prompt for a reference. Unsupported phrasing may still require the guided workflow. Appointment lists, availability, status, follow-up lists and waiting lists can be retrieved independently. The agent never determines clinical urgency.
- A request ID and message fingerprint protect retries. The server commits the action, decision and pending notifications together. Delivery runs separately and uses the existing worker for retries. Admin chat supports “Show appointment agent execution history”. The authenticated administrator activity API is `GET /api/appointments/agent/activity`. A delivery record shows which audience received an in-app notification.
- Gemini is optional for report classification. The deterministic planner, selections, confirmations and scheduler continue independently. Logged fallback messages omit prompt contents and credentials.

## Verification

| Executed check | Result |
| --- | --- |
| test_chat_repair.py | 13 passed on synthetic records. Includes exact confirmation, changed and expired slots, duplicate requests, revoked login, stale tokens, unauthorized cancellation, ambiguous rescheduling, read-only queries, waiting list, alternative consent, Gemini timeout and notification outage recovery. |
| test_autonomy.py | 30 passed including all 15 scenarios, cancellation-driven allocation without chat, concurrency, restart, lease takeover, permissions and failure recovery. |
| test_platform.py | 15 passed including existing guided booking, conflict, reschedule, cancellation, role checks and other agent regressions. |
| Browser workflows | Chrome passed phone and desktop login, chat tables, phone booking visible on desktop, logout, profile controls, clinical controls, module chats and two-way synchronization. |
| Browser typing | Final regression passed 24 combinations across all four role dashboards and all four agent pages at 375 × 800, 800 × 375 and 1366 × 768. Checked each character, long text, arrow movement, Space, Backspace, focus, caret and outside scroll. Patient Enter and double-click submission made one request each. Viewport reduction to 375 × 390 simulated a keyboard. |
| Live comparison | Appointments, patients, doctors, lab reports, prescriptions and inventory rows matched the pre-repair snapshot after restart. Tests used disposable or in-memory databases. |

Reproduce from the project root. The cause-isolation test is a diagnostic probe. Its original measurements above were taken before the CSS correction.

```powershell
.\myenvai\Scripts\python.exe test_chat_repair.py -v
.\myenvai\Scripts\python.exe test_autonomy.py -v
.\myenvai\Scripts\python.exe test_platform.py -v
Set-Location mobile_app
npm.cmd ci
node --test tests/chat-scroll.test.cjs
node --test tests/workspace.test.cjs
npm.cmd run sync -- android
Set-Location android
.\gradlew.bat assembleDebug
```

## Android

Capacitor 7 hosts Flask through the existing native HospitalActivity. The Android frame already consumes keyboard, bars and cutout insets. No additional native keyboard adjustment or packaged UI change was needed. The hosted script and stylesheet fixes take effect on reload. npm ci, Capacitor sync and Gradle assembleDebug with forced task execution succeeded. All 168 Gradle tasks ran.

[Debug APK](../mobile_app/android/app/build/outputs/apk/debug/app-debug.apk) verified on 24/12/2026 at 10:04:38 PM local modification time, 4,122,599 bytes. Package org.hsas.medicore, version 1.2 code 3 and prior debug signing certificate retained. Archive CRC and all three packaged launcher assets matched. APK SHA-256 d4c6b9a184bf4a25bd24f8714645ae66f7dace9e2555d19612a54768ef2c0745. The unchanged packaged content explains the unchanged digest.

No Android device was connected. On the POCO M7 5G verify actual keyboard open and close, portrait and landscape typing, gesture navigation, Back, swipeable tables and reconnecting through the tunnel. No physical Android, native push or live Gemini quota test is claimed.

## Files

- Backend changes in app.py, agents/appointment_ops.py, services/appointment_api.py and new services/appointment_dialog.py.
- Hosted changes in static/hsas-responsive.css, static/hsas-display.js, static/role_chat_widget.js and templates/dashboard.html, appointment.html, diagnostic.html, inventory.html, lab.html and patient_flow.html.
- New test_chat_repair.py, mobile_app/tests/chat-cause.test.cjs and mobile_app/tests/chat-scroll.test.cjs. Updated .gitignore and added this guide.
- [Backup](../HSAS-before-chat-repair.zip) has 439 CRC-checked entries including the working source, SQLite snapshot, reports and previous APK. It omits earlier ZIP files, installed environments, caches and reproducible intermediates. Keep the archive private.

