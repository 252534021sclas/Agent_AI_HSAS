# Conversation scrolling regression report

## Reproduction

Each dashboard was opened in Chrome against an isolated Flask instance. The test inserted 65 numbered synthetic messages and held the next assistant response until after a wheel gesture. Measurements are CSS pixels. A higher scrollTop means the reader moved toward the latest message.

| Before the change | Observation |
| --- | --- |
| Admin and Doctor at 1366×768 | Panel height reached 5,715 and 5,741 pixels. The transcript had zero internal scroll range. |
| Appointment, Diagnostic, Inventory and Patient Flow at 1366×768 | Panel height reached 7,767–7,787 pixels. The transcript had zero internal scroll range. |
| Lab at 375×800 | Scrolling up moved the reader from 7,048 to 6,668. The reply forced the position to 7,277. |
| Patient at 375×800 | After scrolling up 75 pixels to 6,836 the reply jumped to 7,149. |
| Doctor at 375×800 | After scrolling up 75 pixels to 6,458 the reply jumped to 6,771. |

The shared floating-chat CSS removed the message height on desktop without giving six parent panels a constrained flex layout. Long transcripts expanded above the screen. Lab wrote scrollHeight on every append. The shared widget removed the typing indicator before measuring the distance from the bottom and also queued delayed scrolling. A separate viewport handler wrote the transcript position during layout changes. The mobile wheel test reproduced the reply jumps. It did not show continuous scrolling while idle.

The earlier per-character dashboard movement was already addressed by the existing caret spacing and focus changes. Those protections remain in place. No new typing handler or wheel/touch cancellation was introduced.

## Changes

- **static/chat-scroll.js** provides one controller per transcript. It measures a 50-pixel following threshold before replacing the typing row. Sending a message or choosing the down arrow returns to the latest message. Readers farther up stay in place. Set data-bottom-threshold on the transcript to tune the threshold.
- **static/role_chat_widget.js** uses that controller for submissions, typing and replies, including errors. No queued smooth scroll remains.
- **static/hsas-display.js** handles viewport geometry separately from following messages. It no longer moves the transcript or restores a stale window position.
- **static/hsas-responsive.css** constrains desktop panels, keeps header and composer outside the transcript, allows native panning and horizontal table scrolling and removes the page-wide overflow lock.
- **templates/admin.html**, **dashboard.html**, **doctor.html**, **lab.html**, **appointment.html**, **diagnostic.html**, **patient_flow.html** and **inventory.html** load the common controller. Patient history renders as a batch, preserving rows already on screen. Existing history limits and server storage remain unchanged.
- **services/platform_access.py** allows the exact new static filename. No other access rule changed.
- **mobile_app/tests/bidirectional.test.cjs** implements the long-conversation checks. **.gitignore** excludes HSAS-before-bidirectional.zip. This report is **documentation/Chat-scrolling.md**.

## Verification

Chrome tests used desktop 1366×768, portrait 375×800 and landscape 800×375. Checks covered all eight assistants. With the fix, the Admin desktop panel measured 560 pixels high with 5,155 pixels of independent scrolling. A 380-pixel upward scroll stayed at 4,775 when the answer arrived. Lab portrait stayed at 7,395. A 75-pixel scroll preserved the reading position and a 20-pixel scroll followed the new reply.

The browser test also checked both wheel directions, emulated touch swipes, message counts, keyboard and touch activation of the latest button, reaching each boundary, prepending history, polling where available, typing, independent table scroll offsets, repeated controller binding and shrinking the viewport to 420 or 260 pixels high. Delayed responses are synthetic to make timing repeatable. Python tests use disposable databases or an isolated copy.

| Python suite | Passed |
| --- | ---: |
| test_platform.py | 15 |
| test_language.py | 11 |
| test_chat_repair.py | 13 |
| test_autonomy.py | 30 |

These include all 15 appointment scenarios. Expected errors during injected failure and retry tests were logged. No changes were made to the scheduling policy, database schema or AI agents.

Run the browser checks from mobile_app with the existing Node dependencies and Chrome installed.

```powershell
node --test tests/bidirectional.test.cjs
node --test tests/chat-scroll.test.cjs
node --test tests/workspace.test.cjs
```

For a shorter run, set CHAT_ONLY to a comma-separated subset of admin,patient,doctor,lab,appointment,diagnostics,inventory,patient-flow. Leave CHAT_BASELINE unset for assertions.

## Delivery and device checks

The Flask process was reloaded and the four shared JS/CSS responses matched the files on disk. Android loads these pages over the existing hosted connection. The native activity and three launcher assets matched the pre-change archive, so the existing APK is unchanged. Refresh previously open pages or fully reopen the app. Keep the private archive secure because it contains a database snapshot. It excludes prior ZIP files, dependency installations and reproducible build caches.

No Android device or configured emulator was available. Chrome touch events and viewport resizing simulate gestures and limited space. On the POCO M7 5G, check slow and fast flings, horizontal swipes on report tables, rotation, keyboard opening and closing, and Android Back. Verify physical touchpad inertia separately. Use a test account and a non-mutating command while reading older messages.

## Additional browser results

The existing chat-scroll suite passed all eight pages at three sizes. Starting from a window position of 300 pixels, each recorded typing and editing step stayed at 300. The workspace suite passed the four role dashboards and agent pages, including a booking from a phone-sized session visible to a separate desktop session. These were Chrome browser sessions.
