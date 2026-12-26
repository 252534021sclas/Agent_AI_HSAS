# HSAS mobile layout and regression report

## Deploy the two parts together

The existing Android launcher opens the configured HTTPS Flask site. Android supplies the WebView window, uploads, session cookies and report downloads. Flask supplies the actual dashboards, shared scripts, tables, chatbots and agent responses. Deploy the templates and static files with the app. An APK update alone cannot update an older Flask server.

From the project root restart the existing Flask process with `.\myenvai\Scripts\python.exe app.py`. Keep the existing HTTPS tunnel pointed at the same service. Refresh the site, or reopen the phone app. Install [the debug APK](../mobile_app/android/app/build/outputs/apk/debug/app-debug.apk) over the previous debug installation with the same signing key. Keep the configured hospital HTTPS address. No new database, package dependency or backend setup is required.

## Changes and files

- All 11 active pages under `templates/` use device width, initial scale 1.0 and viewport-fit cover. Files are admin.html, appointment.html, dashboard.html, diagnostic.html, doctor.html, index.html, inventory.html, lab.html, login.html, patient_flow.html and signup.html.
- `static/hsas-responsive.css` handles card grids, typography, short screens, touchscreen sizing, wrapped inputs and actions, scrollable tables, notifications, dialogs, the drawer and independently scrolling chat history. The login selector uses two columns on phones. The original branding and role controls remain in place.
- `static/hsas-display.js` moves the original navigation controls into a native dialog below 1024 CSS pixels and restores them on wider screens. The script also tracks the visible viewport, wraps new tables locally and dismisses overlays from Android Back. It retains display formatting and revision polling.
- `mobile_app/www/index.html` and `mobile_app/www/workspace-assets/style.css` handle launcher sizing and safe areas. Capacitor copied both into `mobile_app/android/app/src/main/assets/public/`.
- `mobile_app/android/app/src/main/java/org/hsas/medicore/HospitalActivity.java` measures the WebView inside a frame padded by the union of system bars, cutout and keyboard insets. The frame consumes the insets. The existing adjustResize configuration stays in place. Pinch zoom remains available. `mobile_app/android/app/build.gradle` increments the Android version.
- `mobile_app/tests/responsive.test.cjs` and `mobile_app/tests/overlays.test.cjs` add layout and dialog checks. `mobile_app/tests/workspace.test.cjs` separates current screenshots from the previous restoration evidence. `.gitignore` excludes local evidence and the private backup.
- The generated APK, this report and the evidence under `documentation/responsive/` accompany the source. No Flask, agent, API, database schema or conversation code changes.

## Executed tests

| Check | Observed result |
| --- | --- |
| Headless Chrome viewport matrix | 338 combinations passed. All measured page overflow values were zero. No detected uncontained wide tables, overflowing button or link labels, or overlapping adjacent form controls in the sampled checks. |
| Drawer | Open and JavaScript Back on nine navigation pages at 360px. Add Doctor also opened from the drawer. |
| Chat | 32 panel checks across four role and four module pages at 360 and 768px in both orientations. Input in view, history had positive height without horizontal overflow, Back handled. |
| Dialogs | Initial run found admin inline display could override Back. After using the original dismiss handlers, 21 of 21 checks passed. Doctor, lab, bed, appointment, report, stock and result dialogs at 320×560, 360×320 and 768×370. Dialog tests exercise layout directly without submitting records. |
| Flask | 15 of 15 integration tests passed. Includes registration, authentication, roles, sessions, notifications, booking and changes, chat, flow, inventory, lab, prescriptions, report generation and upload/download, tunnel and staff access, and unavailable AI handling. |
| Browser workflows | Passed desktop and mobile role login, four role chat table replies, reduced 360×420 input visibility, chatbot booking visible on desktop, logout, admin inventory shortcut, four agent chat replies and two-way inventory synchronization. |
| Android | npm ci, Capacitor sync and Gradle assembleDebug succeeded. Final sync and repeat build succeeded. APK CRC and signature verified. All three launcher assets matched www byte for byte. |

The matrix covered home, login, staff login, signup, four role dashboards, four agent pages and the packaged connection screen. Widths were 320, 360, 375, 390, 412, 430, 480, 600, 768, 1024, 1280, 1440 and 1920 CSS pixels, with heights rounded from 1.65 and 0.625 times each width. Chrome used a touch-enabled mobile context for the matrix. The workflow suite also used a desktop browser context. The checks sample rendered states and do not exhaust every possible record, pop-up or overlap. The final Back handler correction was retested with the dialog suite.

[Measurements](responsive/after/measurements.json) · [Before](responsive/before/) · [After](responsive/after/) · [Functional screenshots](responsive/functional/)

The before and after sets each contain 26 screenshots at 360×800 and 1440×900. Keep them private. Screens can include information from the database copy. At 360px the original admin header occupied three rows. The new header fits the brand and menu on one row. The original login role labels crowded the four narrow cards. The two-by-two arrangement keeps the labels inside their cards.

The harness opens the live source read-only and writes to an in-memory SQLite copy. Live and backup table comparisons during testing found one user last_active value changed, with no changed clinical records or test credentials in the live database. No live data was reverted. The private [pre-change backup](../HSAS-before-responsive.zip) includes project files, the database, reports and prior APK. It excludes earlier archives, installed dependencies, caches and reproducible build intermediates.

## Reproduce on Windows

Run from the project root. Chrome needs access to the site's existing CDN assets. The original launcher is plain HTML, CSS and JS, so sync performs the frontend copy directly.

```powershell
.\myenvai\Scripts\python.exe test_platform.py -v
Set-Location mobile_app
npm.cmd ci
node --test tests/responsive.test.cjs
node --test tests/overlays.test.cjs
node --test tests/workspace.test.cjs
npm.cmd run sync -- android
Set-Location android
.\gradlew.bat assembleDebug
```

APK version 1.2, code 3, package `org.hsas.medicore`. File modification time 24/12/2026 08:22:22 PM local, 4,122,587 bytes. SHA-256 `d4be2a36178c6ce9fcfa26f48b0700bd2183666c8570e6d66b66f3ee7addebdf`. Debug signing certificate SHA-256 `b49e5387ccb3d59abfa747a518ad757057d4d7c6897eeb3579ffcaf08ceb6b7c` matches the previous build.

## Remaining POCO M7 5G checks

No device or Android virtual device was available. Chrome resizing simulates reduced space and cannot verify a real keyboard or Android window insets. Exact POCO CSS dimensions depend on display and text scaling. No live Gemini call was made.

1. Install the update and check the saved server address, sign-in and session after backgrounding. Sign out and confirm Back cannot reopen protected pages.
2. With gesture navigation and again with three buttons, rotate in both directions. Check the camera cutout, status bar and bottom bar, at default and enlarged display and font settings.
3. Open a role chat, type with the keyboard visible, scroll older history, send a long message and scroll a wide response sideways. Verify the composer and latest reply stay reachable. Repeat in landscape.
4. Check Back with the keyboard, drawer, notification panel, chat and edit dialog. Try date and time controls, file selection and a report PDF download, open and share using authorized test data.
5. Check the current HTTPS tunnel on mobile data and Wi-Fi. Verify browser and phone see the same test updates. Use a test environment for writes.

