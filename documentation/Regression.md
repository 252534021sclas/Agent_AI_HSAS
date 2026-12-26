# HSAS restoration and regression report

Tested on Windows on 24 December 2026. The Android artifact is a signed debug build. Native device acceptance is still open.

## What the comparison found

- The pre-upgrade ZIP contained the root Flask application and a second older backend/frontend tree. The active application uses the root templates, static files, agents, services and database/hospital_realistic.db. The older tree was left untouched.
- All 151 original route registrations and all original agent functions remain. The upgrade redirected successful logins to a separate client and added Workspace links. That interface bypassed the original role-specific chat widgets, patient follow-up and selection controls, dashboards and richer module pages. The mobile client now presents the original site instead. No second set of agent implementations is maintained.
- The four original role cards, signup layout, original dashboard panels, navigation, chat styling, colors, icons, profiles, tables, reports and notification views are back. Original branding in the ZIP includes MediCore and MediCore AI. The new workspace sidebar, mobile bottom tabs and workspace-only forms are no longer the entry point. Staff-only role choices use /login?staff=1.
- Original shared chat widgets, lab-specific chat, patient quick actions and existing agent routes are used. Additional fixes cover repeated patient prompts, early workflow history, conflicting slots, cancellation after rescheduling, notifications to both parties, correct queue and bed row handling, flow status names, scoped diagnostic access, and the report upload status sequence.
- Original styles and scripts remain the reference. A small shared display layer fits chats to the mobile visual viewport, makes table containers scrollable, converts displayed dates and times, polls the revision endpoint, and connects existing dashboard cards to original modules. API date fields, input values and database timestamps remain machine-readable. Browser-native date and time controls still follow device locale.
- The original SMTP secrets, plaintext login comparison, hardcoded Flask secret and automatic reseeding were not reinstated. Upgraded auth, active-user checks, secure report access, REST endpoints, stock prediction outage handling, appointment locking, bed admission and discharge integration remain in place. Original demo chart data in the administrator template is unchanged.

## Data integrity

The existing pre-upgrade archive was inspected and separately extracted. The new HSAS-before-restoration.zip passed CRC checks with 16,795 entries, including the previous debug APK and mobile source. The one inaccessible temporary folder was independently checked and found empty. Both archives contain sensitive records or credentials and should remain private.

The active working database had 76 tables, including the original 73 and platform_sessions, platform_failures and platform_changes. Relative to the original ZIP it contained three additional appointments, three additional notifications, one additional doctor slot and six additional audit log rows. No original table definition changed. The working database was retained. All pre-restoration database and PDF files compared byte for byte with the new backup after testing. The active database SHA-256 was 6d3499855a6873913f19dab0bfa638e5e85c5a6d53a19897dce73e1cd9116d32.

Tests used in-memory SQLite snapshots, test-only credentials, isolated patient and lab actions and suppressed external delivery. The upload integration test generated a real PDF under a temporary test folder. No password migration or seed command ran against the live database.

## Desktop screenshot comparison

The same Chrome version and 1366 × 850 viewport rendered the older template and static files and the restored pages against equivalent isolated data. The reference used the current backend with the original template loader. The tests compared decoded image pixels and geometry, font and color properties of visible navigation, headings, forms and identified buttons. This comparison covers the initial viewport, not every possible scroll position or dialog. Smaller time and content differences are included in the pixel measurement. Treat screenshots as private because they can include hospital data.

| Page | ZIP reference | Restored | Changed pixels | Measured layout |
|---|---|---|---:|---|
| Login | [Before](comparison/login-original.png) | [After](comparison/login-restored.png) | 0.000% | Matched |
| Registration | [Before](comparison/signup-original.png) | [After](comparison/signup-restored.png) | 0.000% | Matched |
| Administrator | [Before](comparison/admin-original.png) | [After](comparison/admin-restored.png) | 0.000% | Matched |
| Patient | [Before](comparison/patient-original.png) | [After](comparison/patient-restored.png) | 0.000% | Matched |
| Doctor | [Before](comparison/doctor-original.png) | [After](comparison/doctor-restored.png) | 0.070% | Matched |
| Lab | [Before](comparison/lab-original.png) | [After](comparison/lab-restored.png) | 0.083% | Matched |

Phone-sized chat captures are available for [Administrator](comparison/admin-phone.png), [Patient](comparison/patient-phone.png), [Doctor](comparison/doctor-phone.png) and [Lab](comparison/lab-phone.png). These are Chromium screenshots, not captures from an installed APK.

## Executed automated checks

The final test_platform.py run passed 15 tests.

| Test | Verified |
|---|---|
| test_auth | Bad login, unauthorized requests, direct static PDF blocking, input and origin validation, hashing and token logout |
| test_roles | Login, dashboard responses, role permissions, notification access, session logout for six roles |
| test_tunnel_and_limited_staff | HTTPS origin forwarded to HTTP with matching hostname, staff redirects, limited staff queries and denied discharge command |
| test_booking | Available future doctor slot, booking, duplicate rejection, browser visibility and cancellation |
| test_chat_booking_and_changes | Two session selections for one slot, booking, stale confirmation refusal, reschedule, cancellation, persisted history and patient/doctor notifications |
| test_chat_commands | Admin inventory, doctor patients, patient appointments, lab and diagnostic tests, flow beds/queue/alerts and denied admin command |
| test_registration | Patient creation, search, linked arrival and duplicate detection |
| test_flow | Walk-in, movement, available bed allocation and discharge |
| test_lab | Request, collection, processing, results, analysis and readiness with file generation isolated |
| test_report | PDF header from generated bytes and unauthorized report denial |
| test_report_upload_download | Diagnostic text upload, workflow advancement, actual PDF output, patient download and receptionist denial |
| test_prescription_download | Own text download, administrator denial and unknown prescription |
| test_inventory | Staff stock write, revision change and browser readback |
| test_alerts_and_session_policy | Inventory alert, expiry, reorder, supplier, flow and lab alert endpoint responses and inactive account rejection |
| test_unavailable_ai | Unavailable model response produces HTTP 503 without fabricated prediction |

The second layer was a Playwright end-to-end test. It passed the four original browser logins and destinations, opened each role chatbot, submitted actual commands, checked response tables, measured the chat input at a reduced 360 × 420 viewport, closed chats via the back handler and checked logout. A patient booking through the phone-sized chat was visible to the browser. The test opened the administrator stock shortcut, exercised all four module chat pages and observed changes to inventory propagate in both directions between separate sessions. The first comparison attempt timed out waiting for complete network inactivity. The final run used actual page load, font readiness and widget-specific checks because dashboard polling continues in the background.

## Build verification

npm ci and Capacitor synchronization completed for Android and iOS. Gradle assembleDebug completed. The final APK passed ZIP integrity and Android apksigner verification. Android aapt reported org.hsas.medicore, version 1.1, code 2. The previous build had the same package, version 1.0, code 1. Signing certificate SHA-256 matched the previous APK. The launcher script in the APK matches www and the synchronized iOS copy. No SQLite database, hospital PDF or Python source was packaged.

- APK SHA-256 — 19f54c6085b324ef65c1daae0c191448be2e50459a8feac0b759d8f10fb9bd40
- Debug signing certificate SHA-256 — b49e5387ccb3d59abfa747a518ad757057d4d7c6897eeb3579ffcaf08ceb6b7c

## Not verified and manual acceptance

1. No device appeared in adb devices. The emulator had no configured AVD, its image directory contained installation metadata only and the hypervisor driver check failed. Installation over the existing app, saved server migration, live ngrok connectivity and Android WebView behavior require a device. Use a synthetic account on a trusted test host. Check initial connection, a changed tunnel address, lost connectivity and reconnect.
2. Open each chatbot in portrait and landscape, use the physical on-screen keyboard, scroll a long response and use Back. Open a PDF, save it to an approved location, share it with an approved viewer, download a prescription, then sign out and verify protected content is unavailable.
3. iOS assets and the native launcher were synchronized. CocoaPods, Xcode, signing and runtime checks require a Mac. No iOS build is claimed.
4. GEMINI_API_KEY was absent. The outage path was tested. No live model call, SMTP email, push delivery or public tunnel was exercised.
5. Not every free-text intent, administrative edit, family workflow, prescription issuance, alert threshold, supplier transfer, stock reorder approval, report correction, exceptional appointment path or browser locale was tested. Alert endpoint checks do not prove every alert trigger. Perform these with authorized synthetic records before rollout.
6. The restored original UI includes external CDN scripts and legacy demo content. Review third-party access, shared/default credentials, access scopes, logging, server configuration and clinical correctness before using real patient data. This is not a clinical or security certification.

