# 7. Testing strategy

## Goal
Show that each class in the services layer (see [components](05_components.md)) follows its rules, and that permissions and privacy hold, with no network, no AI model and no real clock.

## Approach
- **Automated tests with pytest** (`pytest -q`). Each test gets a new temporary SQLite database (`tests/conftest.py`). Most tests call the services directly; route tests use the Flask test client to check permissions and responses.
- **Automated tests of the sound code in the browser** (`/debug/js-tests`). `static/js/tests/audio_tests.js` checks the protocol, the listener's decoding and the emitter's schedule with no microphone and no speaker: the listener gets made-up readings every 12 ms, and the emitter plays into a fake oscillator that records what it was told. They need no extra tools (no Node), and they can run in the phone's own browser, which is the one that decodes in class.
- **Fakes instead of outside systems:**
  - `FakeClock` (`tests/fakes.py`) moves time forward by hand, so the 4-second windows, the 8-second code life and sample closing are exact.
  - `FakeTranscriber` and `FakeLLM` (in `test_recordings.py` and `test_ai_grading.py`) replace Whisper and Gemini.
  - A fake Google verifier, and tokens signed with our own test keys, replace Google sign-in.
- **Layers:** routes only call services, so testing the services covers the rules. Route tests check that each role sees and does only what it should.
- **Real runs** for what the fakes can't show: Google sign-in, the Tailscale address, and a real recording and a real submission through Whisper and Gemini (see the [tools report](01_tools_report.md)).

## Test levels
| Level | What | How |
|---|---|---|
| Unit | One service class and its rules | pytest, a temporary database, fakes for time, AI and Google |
| Unit (browser) | `AudioProtocol`, `AudioTokenListener`, `AudioTokenEmitter` | `/debug/js-tests`, made-up readings and a fake oscillator |
| Integration | Routes, permissions, sign-in, the response a page gets | pytest with the Flask test client |
| System (manual) | The whole app on real devices: sound in a room, Google sign-in, Tailscale, Whisper and Gemini | By hand, with phones and the classroom computer |

## What is not covered by automated tests, and why
- **The real speaker and microphone.** The decoding logic is tested in the browser, but whether a phone hears the signal depends on the room, the speaker and the phone, so it is checked by hand with the `/debug/audio` page.
- **The chat screen in the browser.** The server side of every request it makes is tested, and the screen itself is checked by hand.
- **The quality of the AI output.** A test can check the format and the rules (deductions that add up to what the grade lost, a suggestion that stays hidden until the lecturer approves it), but not whether a summary is good. We checked that on a real recording and a real submission.

## Test map
258 pytest tests in 20 files and 12 browser tests, all passing.

| Class under test | File | Tests | What it checks |
|---|---|---|---|
| `TokenClock`, `AudioTokenService` | `test_tokens.py` | 6 | symbols round trip, check symbol, a new code every window, valid for at most two windows, tied to the sample and the secret |
| `AttendanceService`, `AttendanceReport` | `test_attendance.py` | 26 | 5-sample limit, one open sample per course, replayed and wrong codes, lockout after 5, closing time, duplicates, manual marks, report percentages, CSV with BOM, old records migrated |
| `AttendanceAppealService` | `test_attendance_appeals.py` | 4 | appeal only after closing and only once, accept marks present, reject without a reason |
| `ChatService`, `SenderMask`, `ReactionService`, `ReadReceiptService` | `test_chat.py` | 40 | anonymity by role (including replies, search and pins), one reaction per user, deleting, read receipts, locking, pins (up to 3), search |
| `PollService` | `test_polls.py` | 13 | one vote per user that can be changed, the creator doesn't vote, anonymous and open polls, only lecturers create |
| `RecordingService`, `BackgroundJobRunner`, `LessonSummarizer`, `GeminiProvider` | `test_recordings.py` | 35 | status flow, a failed summary keeps the transcript, retry, drafts hidden from students, editing, private feedback, Gemini retry and fallback |
| `AssignmentService` | `test_assignments.py` | 11 | late submissions, replacing a file until grades are published, hidden grades, appeals, permissions |
| `ExamService`, `Gradebook` | `test_gradebook.py` | 14 | weights up to 100%, only published grades count, grade import, solution publishing closes submission, zeros, exam appeals |
| `AIGradingService`, `SubmissionReviewer`, `ClassComparer` | `test_ai_grading.py` | 10 | suggestions only, approve one or all, class note, copy flag, only new work is reviewed, deductions in the feedback, reading documents |
| `ContentService` | `test_content.py` | 5 | blocks in order, moving, editing, students can't add |
| `UserService`, `StudentImporter` | `test_users.py` | 11 | CSV and Moodle XLSX import, duplicate and invalid emails, the last admin is protected |
| `GoogleTokenVerifier`, admin email | `test_google_signin.py` | 20 | signature, audience, expiry, verified email, only registered users, `Secure` cookie over HTTPS, the development-mode strip, moving the sign-in page off an IP address |
| `SignupService` | `test_signups.py` | 4 | validation, approve and reject, the full path to signing in, the bot trap |
| `RequestService` | `test_requests.py` | 9 | who can see a request, status changes, deletion after 7 days, admins can reply without a name |
| `EnrollmentService`, routes | `test_permissions.py` | 13 | course roles, outsiders blocked, admin-only pages, sign-in flow |
| Public pages | `test_pages.py` | 3 | privacy and terms pages are open to everyone |
| Static files (`web_speed.py`) | `test_web_speed.py` | 2 | versioned files with long caching, compressed text |
| Display names (`models.py`) | `test_names.py` | 10 | the greeting and the avatar letter skip titles like ד״ר, פרופ׳ and מר |
| Browser tests of the sound code (served and in sync with the server) | `test_js_tests.py` | 2 | the page loads the sound scripts and their tests; the JS test vectors are the server's own encoding |
| `AudioProtocol`, `AudioTokenListener`, `AudioTokenEmitter` (in the browser) | `static/js/tests/audio_tests.js` | 12 | every server vector decodes, all 4096 codes round trip, a broken check symbol or length is refused, the tones fall in separate FFT bins, two frames fit in a code window, a code needs two identical reads, an echo doesn't change it, a quiet tone is ignored, the emitter's tones and timing |
| Start-up checks, `SafeCsvWriter` | `test_safe_setup.py` | 20 | real sign-in refuses a missing, public or short secret; mock sign-in is off when the setting is missing; names that Excel would run as formulas are exported as text in the attendance and grade CSVs |

## Checking the sound in a room
The speaker and the microphone are checked by hand in the room, since automated tests can't reach them:
1. On the classroom computer, open `/debug/audio` and play the test signal.
2. On a phone, open the same page and start listening.
3. From the far end of the room, check that the level rises and the decoded code matches the computer.
If a phone still can't decode the signal, the lecturer marks the student by hand.

We ran this check in an auditorium, with the computer's own speaker and with an external speaker, and attendance by sound worked with both.

## Done when
- All pytest tests pass.
- The sound check above decodes the code on the phones.
