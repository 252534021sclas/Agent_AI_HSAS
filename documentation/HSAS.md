# Agentic AI HSAS • Restored original website and mobile app

## Start here

Use the existing project root on Windows. The active site is served by Flask. Do not serve the folder with a static file server. The workspace contains databases, reports and a private backup.

```powershell
Set-Location C:\Users\Dell\Desktop\Agent_AI_HSAS
.\myenvai\Scripts\python.exe -m pip install -r requirements.txt
.\myenvai\Scripts\python.exe app.py
```

Restart the existing Flask process after updating the code. Keep the current ngrok tunnel pointing at its existing Flask port. Open [the login page](http://127.0.0.1:5000/login). Sign in with an existing account. The original four role cards and original MediCore AI branding come from the pre-upgrade ZIP. The separate workspace has been retired. The old /workspace link redirects to the authorized dashboard.

| Account | Destination | Original assistant |
| --- | --- | --- |
| Administrator | /admin-dashboard | /chat/admin |
| Patient | /dashboard | /chat/patient |
| Doctor | /doctor-dashboard | /chat/doctor |
| Lab | /lab-dashboard | /chat/lab |

For the extra Receptionist and Inventory Staff roles added during the upgrade, open [/login?staff=1](http://127.0.0.1:5000/login?staff=1) or select the staff option in the phone server settings. These accounts use the existing patient-flow or inventory page. Only administrators can provision privileged accounts. Public signup continues to create patient accounts only, even though the original signup page also depicts a doctor option.

On the administrator dashboard, tap Total Appointments, Bed Occupancy, Stock Alerts or Lab Queue Overview to open the corresponding original module and its chat. On the doctor dashboard, Today Appts, Pending Lab and Emergencies are shortcuts. Use the original chat toggle, quick actions and message input. Appointment chat supports department or symptom prompts, doctor and slot selections, and confirmation. The Lab assistant starts a fresh conversation on refresh, as in the reference.

For a fresh Python environment use Python 3.13, run `py -3.13 -m venv .venv` and substitute `.venv` for `myenvai`. Use the existing database or a protected restore of it. Normal startup no longer seeds, resets or rebuilds the database. Do not run the legacy seed, reset or default-user utilities against a working database.

### Credentials and first deployment

Before network deployment, stop all writers and take a fresh private backup. From the project root run

```powershell
.\myenvai\Scripts\python.exe -m flask --app app hash-passwords
.\myenvai\Scripts\python.exe -m flask --app app set-password
```

The first command converts remaining plaintext account passwords in place. It skips existing hashes and may take several minutes. The second prompts for a single username and a new password without echoing it. It also revokes that user's sessions. Repeat for shared or default credentials. Hashing does not make a shared password unique. New accounts and successful legacy logins already use Werkzeug password hashes. A doctor created automatically by the legacy chat command now needs a password set by an operator. Disable unused accounts. Keep the original ZIP and legacy copies encrypted and access-restricted. Rotate any credentials found there. Never commit them or ship them inside the apps.

### Connect a real phone

Use a hospital-controlled HTTPS origin reachable on the device, with a trusted TLS certificate. The loopback URL above is local to the computer. The app only accepts HTTPS origins at the server root. With an existing ngrok tunnel, enter its current HTTPS origin. There is no need to set up a second proxy for an existing working tunnel. Do not put patient data on a public development tunnel.

For permanent hosting only

1. Configure a stable random `HSAS_SECRET_KEY` through a secret manager, identical across workers. Without it a temporary key is generated on each process start. Set `HSAS_HTTPS=1` for HTTPS only.
2. Run the server behind a TLS reverse proxy on the same host. One Windows example is below. Configure that proxy to preserve the public Host, overwrite X-Forwarded-Proto with https and forward every route to 127.0.0.1:5000. Keep that port private. Serve downloads through Flask, including /static/reports. Do not expose the repository, SQLite files, backup or report directories directly.
3. Visit the HTTPS address in a browser and enter that same origin in the app. Check certificate trust, firewall, DNS and access to /login before troubleshooting credentials.

```powershell
$env:HSAS_HTTPS='1'
.\myenvai\Scripts\waitress-serve.exe --listen=127.0.0.1:5000 --trusted-proxy=127.0.0.1 --trusted-proxy-headers=x-forwarded-proto app:app
```

Use a single host for the SQLite file. Protect it with host access controls, disk encryption and tested backups. For local HTTP testing remove HSAS_HTTPS from that shell. Browser sessions use a signed HttpOnly SameSite cookie. The hosted phone pages use the same first-party cookie as the website. Separate JSON clients can still exchange credentials for a bearer token. Only its digest is stored in SQLite. Sessions expire after eight hours, and role and active status are rechecked on every protected request. Sign out before switching users. Online logout revokes the session. If logout fails offline, reconnect and sign out again before handing the device to anyone else.

### Integrations

Set GEMINI_API_KEY and GEMINI_MODEL on the server for an available model approved by the hospital. Existing local agent logic remains available without Gemini. The inventory prediction endpoint returns HTTP 503 on an unavailable model. Predictions may create pending reorder requests. Clinical decisions and AI output require authorized human review. Verify approvals and data handling before sending any sensitive text to external providers.

Set HSAS_SMTP_HOST, HSAS_SMTP_PORT, HSAS_SMTP_USER and HSAS_SMTP_PASSWORD on the server for STARTTLS email. Rotate the former credential first. HSAS_DISABLE_EMAIL=1 disables delivery. Notifications appear in the original role dashboards. The retired workspace’s separate 24-hour reminder cards are no longer displayed. No background push provider is configured.

## Android and iOS

### Install this build

The debug APK is [app-debug.apk](../mobile_app/android/app/build/outputs/apk/debug/app-debug.apk). Copy the APK to a trusted Android test device and open it, or connect the device with USB debugging enabled, authorize the computer and run the following command from the project root.

```powershell
& "$env:ANDROID_HOME\platform-tools\adb.exe" install -r ".\mobile_app\android\app\build\outputs\apk\debug\app-debug.apk"
```

The package ID remains org.hsas.medicore. Version 1.1 uses version code 2 and the same debug signing certificate as the prior APK in this project. Do not uninstall the prior app to troubleshoot a signature mismatch. Check the signing identity and device installation first.

The Capacitor launcher keeps the previous hsas-server setting. On a new installation enter the HTTPS origin without /login. Confirm it belongs to the hospital before entering credentials. On Android, press Back from the login page to change the URL. If the old address fails, choose Server settings. A first-time ngrok interstitial may require visiting the site. Do not enter the temporary URL into source files. Restarting the tunnel may change the address.

Android opens the hosted Flask site in a separate same-origin WebView without a Capacitor JavaScript bridge. Back dismisses visible chat, then modal content or navigation history. Sign out explicitly to end the session. Report links use the same authenticated origin and Android offers Open, Save and Share. Downloads are limited to 32 MiB. Temporary cache files are removed on activity destruction during normal shutdown. Saved or shared copies remain under the recipient’s control. Only use authorized destinations. iOS uses the system in-app Safari controller to present the same site and native file handling.

The app requires a network connection. The original pages also use Tailwind, Chart.js, Outfit and Font Awesome from their original external sources. Review third-party script access and local hosting requirements with the hospital before deployment. Flask template, script and agent changes are served to both platforms directly. Rebuild only when the bundled launcher, native code, plugins or configuration change.

### Android debug APK

Install Node 22, Android Studio, JDK 21, Android SDK Platform 35 and build tools. Set JAVA_HOME and ANDROID_HOME or configure android/local.properties through Android Studio. Review and accept SDK licences yourself. From the root run

```powershell
Set-Location mobile_app
npm.cmd ci
npm.cmd run sync -- android
Set-Location android
.\gradlew.bat assembleDebug
```

The debug APK is at `mobile_app/android/app/build/outputs/apk/debug/app-debug.apk`. For a connected test phone, use `adb install -r app/build/outputs/apk/debug/app-debug.apk` from the android directory. For a signed release use Android Studio → Build → Generate Signed Bundle / APK, select the app module and a protected signing key. Keep release keys outside the project. Review the app identifier org.hsas.medicore before distribution. Android minimum SDK is 23. See [Android build commands](https://developer.android.com/build/building-cmdline) and [Capacitor 7 requirements](https://capacitorjs.com/docs/v7/updating/7-0).

### iOS

Use a Mac with Node 22, Xcode 16 or later, CocoaPods and an Apple signing team. Transfer only mobile_app source, excluding node_modules, generated builds, Pods and local.properties. From mobile_app run

```sh
npm ci
npx cap sync ios
npx cap open ios
```

Select the App scheme, confirm the team and signing identifier, then run on a simulator and a device. The Podfile targets iOS 14+. Verify the filesystem privacy manifest and complete the organization's privacy disclosures. Use Product → Archive and Organizer for signed distribution. Run cap sync again after changes to www or plugin configuration.

## Architecture

| Path | Responsibility |
| --- | --- |
| app.py | Active Flask entry point, existing routes, dashboards, agent orchestration and audit hooks |
| agents/ | Appointment, diagnostic, patient flow, inventory, chat and patient feature logic |
| services/platform_access.py | Session registry, role checks, login, staff tools, patient lookup and role dashboard redirects |
| services/ | Existing lab, PDF, reports, chatbot, notifications, history, audit and admin services |
| utils/ | Gemini and SMTP integrations |
| database/hospital_realistic.db | Shared database. Session, authentication failure and change tracking tables are created additively |
| templates/ and static/ | Existing browser pages, widgets and protected report files |
| mobile_app/www/ | Capacitor server settings and hosted login launcher |
| mobile_app/android/ and mobile_app/ios/ | Generated native projects with branded splash and icon assets |
| backend/ and frontend/ | Preserved older copies. They have a different database and are outside the active runtime |
| test_platform.py and mobile_app/tests/ | Isolated Flask integration suite and Playwright client test |

All interfaces use the root Flask process and database/hospital_realistic.db. There is no mobile database. The restored pages keep their existing data loaders and refresh controls. An extra foreground check of /api/v1/revision runs every five seconds. After a change it reloads relevant panels. Editing a form, typing in chat or keeping a modal open defers the refresh. Chat history can also increment the revision. Refresh the page to reload immediately. Existing pagination and data limits remain. Original sample chart values, such as the administrator’s weekly activity chart, should not be interpreted as current hospital metrics.

| Role | Access |
| --- | --- |
| Administrator | All agents, user administration and reports |
| Doctor | Own appointments, assigned patient and diagnostic workflows, shared flow board and existing clinical actions |
| Receptionist | Registration, scheduling, check-in, queue and calling patients. No bed allocation, discharge, reports for individual patients or lab access |
| Lab (Diagnostic Staff) | Lab queue, samples, results, insights, TAT and lab reports |
| Inventory Staff | Stock, supplies, predictions and reorders |
| Patient | Own appointments, diagnostic status, notifications, reports and existing portal |

### API

Send JSON objects with Content-Type application/json. POST /api/v1/login with username and password returns token and authorized modules. Use Authorization with the Bearer scheme for subsequent requests. Browser login remains POST /login. API errors use success=false and message, with some existing business-rule refusals returned in HTTP 200 responses. Check both HTTP status and success.

| Operation | Route |
| --- | --- |
| Profile, changes, sign-out, password | GET /api/v1/me, GET /api/v1/revision, POST /api/v1/logout, POST /api/v1/password |
| Patient search and registration | GET /api/v1/patients?q=, POST /api/v1/patients |
| Appointments | GET /api/appointments, GET /api/appointments/slots, POST /api/appointments/create, PUT /api/appointments/{id}/reschedule |
| Flow | GET /api/patient-flow/entries, POST /api/patient-flow/register, /transition, /allocate and /{id}/discharge under the same prefix |
| Diagnostics | GET /api/diagnostics/tests, POST /api/diagnostics/create, GET /api/lab/queue, PUT /api/lab/tests/{id}/status, POST results and insights under the same test |
| Inventory | GET /api/inventory, POST /api/inventory/create, PUT /api/inventory/{id}/update, POST /api/inventory/predict |
| Other | GET /api/notifications or /api/patient/notifications, POST /api/role-chatbot, GET /reports/{id}/download |

The upgraded registration and password APIs remain available. Their separate workspace controls have been retired with that interface. A walk-in flow entry is not a new patient account. Use an existing linked patient record for bookings and reports. The original lab flow can consume inventory, create alerts and generate PDF reports.

## Verification and release checklist

```powershell
.\myenvai\Scripts\python.exe test_platform.py -v
Set-Location mobile_app
npm.cmd test
```

The test harness copies the current schema and data into memory, changes credentials there and disables outbound email and live Gemini. Run only in a trusted, isolated environment. It expects populated hospital records. The Playwright test uses installed Chrome and a loopback test server. Set HSAS_BROWSER=msedge to use Edge or HSAS_PYTHON to select a different Python executable. It opens the actual hosted Flask pages in desktop and phone-sized Chromium sessions. It does not run an Android emulator. Do not deploy the fixture server.

Before rollout, verify on both native platforms with synthetic records. Check TLS, cold start, small and large screens, background/resume, network loss, session expiry, role changes, correct recipient notifications, PDF sharing and cleanup. Check live Gemini outages and SMTP using approved test accounts. Review older template escaping, external scripts, legacy chat actions, access scopes, audit retention, backups, deployment security and privacy obligations before any clinical use.


For reproducible reference screenshots, extract HSAS-before-upgrade.zip to a protected temporary directory. Set HSAS_ORIGINAL to that directory before running npm.cmd test. The two servers use equivalent in-memory database snapshots with their own isolated changes. The reference mode uses original templates and static files with the current test backend. The comparison does not run the original initialization scripts. Keep the resulting screenshots private.

See [regression results and device checks](Regression.md), [source and schema comparison](Inventory.md) and [modified files](Files.md).
