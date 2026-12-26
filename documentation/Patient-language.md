# Patient Assistant language and layout regression report

24/12/2026 · Agent_AI_HSAS

## What changed

The original full-command parser required a catalog doctor or department after the booking verb. It did not resolve symptoms. The fallback checked for the adjacent words “book appointment” and missed “book an appointment for fever”. A separate helper checked for “ent” anywhere, including inside “appointment”. The previous numeric doctor selection step also rejected new time constraints.

Patient requests through /chat/patient, /api/role-chatbot, /api/chat and the patient appointment branch of /api/chatbot now use one Flask scheduling handler. Explicit diagnostic and staff paths keep their existing access checks. The displayed user message stays unchanged. The service normalizes a separate copy, resolves catalog IDs and consults the existing appointment policy. No new database, scheduler, native plugin or Python dependency was introduced.

- “Book an appointment for fever” starts General Medicine booking. Without automatic selection permission it offers eligible doctors and accepts a preferred time or “any available doctor”.
- “throught pain”, “throt pain”, “throght pain”, “sore throat”, “ent” and “E.N.T.” resolve to ENT when available. Tentative fuzzy matches ask for clarification. The hospital catalog has no Dentistry entry, so tooth pain refers the patient to reception.
- A search or an isolated symptom does not authorize booking. An explicit booking with a named doctor and date, delegated selection or applicable standing preferences can go directly to the scheduling policy. A manual list selection uses a pending confirmation. Unsupported restrictions prompt for clarification.
- The existing session and patient scoped dialog keeps symptoms, catalog choices and dates for 15 minutes. Changing intent, stopping or completing a request clears the pending selection. Permissions, shifts, capacity and conflicts are checked again inside the booking transaction. The existing event log and notification retries apply.
- Gemini is optional. An otherwise unclear request can send allowlisted vocabulary to structured extraction. Only validated suggestions can be shown for clarification. Model output cannot authorize an action. No live Gemini call was tested. Review hospital privacy requirements before enabling an external model.
- Emergency phrases interrupt scheduling and use the local emergency event and notification tables. This is a routing safeguard, not a diagnostic tool or ambulance dispatch. Hospital staff should review the rules before clinical use. Guidance references include [NHS stroke symptoms](https://www.nhs.uk/conditions/stroke/symptoms/) and [NHS shortness of breath](https://www.nhs.uk/symptoms/shortness-of-breath/).

## Changed files

| Path | Purpose |
| --- | --- |
| app.py | Whole-word fallback and shared patient chat endpoints and history |
| services/patient_language.py | New language parser, routing maps, clarification, discovery and multistep planning |
| services/appointment_dialog.py | Authenticated conversation state, safety handling and scheduling integration |
| static/hsas-responsive.css | Keep title and composer steady, constrain tables inside chat |
| templates/dashboard.html | Accessible Patient Assistant controls |
| test_language.py | Synthetic language, consent, recovery and shared-route tests |
| mobile_app/tests/patient-language.test.cjs | Chrome conversation and geometry checks |
| .gitignore | Exclude the private pre-change archive |
| documentation/Patient-language.md and documentation/responsive | Report and local test captures |

HSAS-before-language.zip contains the pre-change source, SQLite snapshot, reports and previous APK. Generated dependencies, earlier archives, caches and reproducible build folders were excluded. Keep it and browser captures private. The live comparison found only scheduler clock and user last-active changes. No live test credentials or appointments were added.

## Executed regression checks

| Suite | Result |
| --- | --- |
| test_language.py | 11 passed including typo variants, routing, fresh intent, confirmation reset, availability, duplicate prevention, structured output and timeout mocks, emergency interruption, shared API and notification assertions |
| test_chat_repair.py | 13 passed including the Sneha Sharma confirmation, stale slot, expiry, doctor alternatives, ownership, waitlist, cancellation, rescheduling and delivery recovery |
| test_autonomy.py | 30 passed including all 15 scenario tests, concurrency, restart, scheduler handoff, retries, consent and capacity |
| test_platform.py | 15 passed including authentication, roles, record operations, agent modules and PDF checks |
| tests/patient-language.test.cjs | Passed in Chrome at 1366×768, 375×740, 800×375 and 320×740 plus reduced heights down to 250 pixels |
| tests/chat-scroll.test.cjs | Passed on eight pages at three sizes, including typing, scroll position, focus and submission checks |
| tests/workspace.test.cjs | Passed in Chrome including a phone-sized booking visible in a separate browser session |

Scenario tests cover allocation, approved absence, waiting list, workload, reminders, missed visits, conflicts, follow-up, clinician priority, delays, diagnostic review, forecast, slot expiry, shifts and inpatient consultation. The scheduler and appointment policy implementations are unchanged. Synthetic fixtures use disposable SQLite databases. Integration and browser tests use isolated in-memory copies. Simulated delivery and retry failures produced expected server log entries.

The baseline desktop and emulated mobile checks did not reproduce header clipping. The updated checks verified the title, close control, input alignment, transcript width and stable background position through three real chat replies. The smaller test heights simulate limited keyboard space. They do not verify Android IME behavior. See local captures under documentation/responsive. The after images include a conversation and reduced viewport.

## Run and build

Open [HSAS login](http://127.0.0.1:5000/login). If the local server is stopped, run the following from PowerShell.

```powershell
Set-Location C:\Users\Dell\Desktop\Agent_AI_HSAS
.\myenvai\Scripts\python.exe app.py
```

Keep the existing HTTPS tunnel connected to port 5000. Reopen the installed app using the same hospital URL. The original dashboard and chat are hosted by Flask. The APK bundles the launcher. A new installation is optional for these hosted changes.

```powershell
Set-Location C:\Users\Dell\Desktop\Agent_AI_HSAS\mobile_app
npm.cmd ci
npm.cmd run sync -- android
Set-Location android
.\gradlew.bat assembleDebug --rerun-tasks
```

Gradle executed 168 tasks successfully. Verified app/build/outputs/apk/debug/app-debug.apk at 10:54:05 PM on 24/12/2026. The APK is 4,122,599 bytes. Its package is org.hsas.medicore, version 1.2 code 3. ZIP integrity, the Android debug signature and all three packaged web assets passed verification.

SHA-256 `d4c6b9a184bf4a25bd24f8714645ae66f7dace9e2555d19612a54768ef2c0745`

## Device checks still needed

No physical Android device or emulator was connected. On the POCO M7 5G, check that the current WebView and keyboard leave the header and input visible in portrait and landscape. Type a long message, scroll a wide table, dismiss the keyboard and close the assistant with Back. Check the HTTPS connection, sign-in persistence and an authorized test booking against the same server. Installation over an existing copy requires a compatible signing key. Do not use the debug APK for production distribution.
