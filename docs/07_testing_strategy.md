# 7. Testing strategy

## Goal
Show that each class in the services layer (see [components](05_components.md)) follows its rules, and that permissions and privacy hold, with no network, no AI model and no real clock.

## Approach
- **Automated tests with pytest** (`pytest -q`). Each test gets a new temporary SQLite database (`tests/conftest.py`). Most tests call the services directly; route tests use the Flask test client to check permissions and responses.
- **Fakes instead of outside systems:**
  - `FakeClock` (`tests/fakes.py`) moves time forward by hand, so the 4-second windows, the 8-second code life and sample closing are exact.
  - `FakeTranscriber` and `FakeLLM` (in `test_recordings.py` and `test_ai_grading.py`) replace Whisper and Gemini.
  - A fake Google verifier, and tokens signed with our own test keys, replace Google sign-in.
  - A fake web (in `test_github.py`) replaces GitHub: a test gives it the projects, or the failure, that a link leads to. The commits of a project are read from small real git projects that the test builds on the disk, and no other test may start git.
- **Layers:** routes only call services, so testing the services covers the rules. Route tests check that each role sees and does only what it should.
- **Real runs** for what the fakes can't show: Google sign-in, the Tailscale address, and a real recording and a real submission through Whisper and Gemini (see the [tools report](01_tools_report.md)).

## Test levels
| Level | What | How |
|---|---|---|
| Unit | One service class and its rules | pytest, a temporary database, fakes for time, AI and Google |
| Integration | Routes, permissions, sign-in, the response a page gets | pytest with the Flask test client |
| System (manual) | The whole app on real devices: sound in a room, Google sign-in, Tailscale, Whisper and Gemini | By hand, with phones and the classroom computer |

## What is not covered by automated tests, and why
- **The JavaScript in the browser** (playing and decoding the sound, the chat screen, the glass effect of the tab bar, sliding and dragging in the calendar). It depends on a real speaker, a real microphone and the phone's browser, so it is checked by hand on phones, with the `/debug/audio` page. The server side of every request it makes is tested.
- **The quality of the AI output.** A test can check the format and the rules (deductions that add up to what the grade lost, a suggestion that stays hidden until the lecturer approves it), but not whether a summary or a grade is good. We checked that by hand:
  - *Summaries:* on a real 87-minute probability class, we compared the summary, the chapters and the feedback with what is said in the recording. The check found real problems, such as a claim about the wrong thing, one chapter of 46 minutes and formulas shown backwards, and we changed the prompts, the choice of models and the page because of it.
  - *Homework:* we gave the checker a real project from another course (a report of 14 pages and the code, with no names) that a person had already graded, and compared the two. The first version mostly praised it, didn't take points off for a function of 178 lines, and in one run said that an explanation was missing when it was on the next page. So now the AI goes over the assignment section by section and writes where each answer is, the lengths of functions are measured by our own code, and the AI has to look again before it says that something is missing. With the last version of the instructions it suggested 86, and the person gave 84. Both took points off for the same main things: ten sections with no screenshots or explanations in the report, and the long function (the AI pointed to the right line). A bug that shows only when the program runs can't be found by reading. This was one submission, and a model doesn't give the same answer every time, so the grade is only a suggestion, and the lecturer sees the list of what was checked.

## Test map
686 tests in 33 files, all passing.

| Class under test | File | Tests | What it checks |
|---|---|---|---|
| `TokenClock`, `AudioTokenService` | `test_tokens.py` | 6 | symbols round trip, check symbol, a new code every window, valid for at most two windows, tied to the sample and the secret |
| `AttendanceService`, `AttendanceReport` | `test_attendance.py` | 26 | 5-sample limit, one open sample per course, replayed and wrong codes, lockout after 5, closing time, duplicates, manual marks, report percentages, CSV with BOM, old records migrated |
| `AttendanceAppealService` | `test_attendance_appeals.py` | 4 | appeal only after closing and only once, accept marks present, reject without a reason |
| `ChatService`, `SenderMask`, `ReactionService`, `ReadReceiptService` | `test_chat.py` | 40 | anonymity by role (including replies, search and pins), one reaction per user, deleting, read receipts, locking, pins (up to 3), search |
| `ChatFiles` | `test_chat_files.py` | 33 | pictures are made smaller, turned the right way up and lose their location, a file that only looks like a picture is refused, videos lose their location, stay the right way up, get a cover and play in parts, limits for a message, a day, a course and the disk, files are deleted with their message, only people in the course can open them, an anonymous message hides the file's name |
| Stars and chat themes | `test_chat_personal.py` | 6 | stars are personal and keep anonymity, theme scope |
| `PollService` | `test_polls.py` | 13 | one vote per user that can be changed, the creator doesn't vote, anonymous and open polls, only lecturers create |
| `RecordingService`, `BackgroundJobRunner`, `LessonSummarizer`, `GeminiProvider` | `test_recordings.py` | 36 | status flow, a failed summary keeps the transcript, retry, drafts hidden from students, editing, private feedback, Gemini retry and fallback |
| `RecordingUploads`, `AudioSplitter`, `ChunkedTranscription`, `GeminiTranscriber`, `FallbackTranscriber` | `test_long_recordings.py` | 25 | continuing a cut-off upload, private uploads, size and disk limits, cuts at quiet moments with nothing lost, a retry transcribes only the missing parts, waiting when Gemini is busy, impossible transcripts refused, the local backup |
| `GeminiProvider`, `CourseTermsWriter`, `BackgroundJobRunner`, formulas (`text.py`) | `test_lesson_texts.py` | 47 | waiting for a good model without using up the daily quota, and asking each of them at least once, a summary from the backup model is marked and can be replaced, the time of a quote, the terms of the course, feedback doesn't hold up a recording, formulas inside Hebrew |
| `AssignmentService` | `test_assignments.py` | 11 | late submissions, replacing a file until grades are published, hidden grades, appeals, permissions |
| `ExamService`, `Gradebook` | `test_gradebook.py` | 15 | weights up to 100%, only published grades count, grade import, solution publishing closes submission, zeros, exam appeals |
| The home page | `test_home_page.py` | 6 | a hidden course leaves only this user's page and can come back, grades are covered until a press |
| `Gradebook` (the general average) | `test_average.py` | 15 | a course counts only when all its parts are published, a failed course counts too, credits, no average before the first final grade, only the student sees it |
| `AIGradingService`, `ClassComparer`, `AIGradingRunner` | `test_ai_grading.py` | 16 | suggestions only, approve one or all, class note, a short README compared to the class, copy flag, only new work is reviewed, a second check that fails or is stopped keeps the earlier suggestion, deductions in the feedback, one submission that fails doesn't stop the others, a given file that can't be read is reported |
| `SubmissionReviewer`, `Places` | `test_ai_review.py` | 65 | every file reaches the model under its name, the list of requirements is kept, a deduction points to the real line, ID numbers don't leave the server, text that talks to the checker is reported in many wordings and an ordinary project isn't accused, a pair is reviewed once and isn't copying, the way a project was built is checked only when someone asked for it |
| `long_functions`, `sizes`, `unusual` | `test_code_measures.py` | 23 | a long function is found with its real length in Python, Java, C, C++, C#, JavaScript, TypeScript and Go, and a long list or a long file of short functions isn't one; only what is much less or much more than usual in the class is mentioned, and a scan isn't a short report |
| `ProjectReader`, `Document` | `test_projects.py` | 33 | which files are read first when a project is too big, what is left out and said, libraries and secrets, pictures inside Word files, Hebrew file names, broken and locked archives, small files that open to a huge size |
| `GitHub` | `test_github.py` | 25 | all the ways to write a link, links inside a PDF or a Word file, the exact version is saved, a clear message for every failure, size and time limits, no other site is contacted |
| `WorkHistory`, `read_commits` | `test_work_history.py` | 43 | only the commits up to the submitted version or of the submitted folder, one person with several addresses is counted once, partners written in a commit are counted and programs aren't, how many lines each commit added (without libraries, files that were only moved, and the commit where a long history was cut), a project that is too big to count in time, what the lecturer should notice, issues as they were when the work was submitted, GitHub or git that don't answer, no names for the AI |
| `SubmittingService`, pairs | `test_submitting.py` | 19 | a link next to a file or inside it, only a file when the lecturer did not allow code, a bad link changes nothing, one submission for two, who can be a partner, leaving a pair, grades of a pair, the history of a project is saved for both and never stops a submission |
| `SubmittedFiles`, routes | `test_code_pages.py` | 12 | the code page with line numbers and the AI's notes, only for the lecturer and the student who submitted, code is shown and never run, only the lecturer sees how the project was built |
| `Meetings`, `MeetingRequests`, `Timetable`, `CalendarSettings` | `test_timetable.py` | 49 | the hours of a course reach everyone in it, changes show at once, own items and hidden hours are personal, who can change what, what a lecturer asks and an admin approves, corrects or refuses, the day, the week, the month, the year and the list, things at the same time, due dates and exams, every kind of repetition, an event that is dragged with all its repetitions, the search, hiding and colouring a calendar, the answers that the calendar's script gets |
| `CalendarExport`, `CalendarImport` | `test_calendars.py` | 40 | what is in the calendar that goes out and what isn't, repetitions as other calendars write them, a personal link that is replaced or closed, other people's events stay closed, weekly, single, whole-day, cancelled and moved events that come in, time zones, importing twice, broken files, links to addresses that aren't calendars |
| `ContentService` | `test_content.py` | 5 | blocks in order, moving, editing, students can't add |
| `UserService`, `StudentImporter` | `test_users.py` | 11 | CSV and Moodle XLSX import, duplicate and invalid emails, the last admin is protected |
| `GoogleTokenVerifier`, admin email | `test_google_signin.py` | 20 | signature, audience, expiry, verified email, only registered users, `Secure` cookie over HTTPS, the development-mode strip, moving the sign-in page off an IP address |
| `SignupService` | `test_signups.py` | 4 | validation, approve and reject, the full path to signing in, the bot trap |
| `RequestService` | `test_requests.py` | 9 | who can see a request, status changes, deletion after 7 days, admins can reply without a name |
| `EnrollmentService`, routes | `test_permissions.py` | 13 | course roles, outsiders blocked, admin-only pages, sign-in flow |
| Pages | `test_pages.py` | 4 | privacy and terms pages are open to everyone, and the tab bar of a course has what the glass effect needs |
| Static files (`web_speed.py`) | `test_web_speed.py` | 2 | versioned files with long caching, compressed text |
| Display names (`models.py`) | `test_names.py` | 10 | the greeting and the avatar letter skip titles like ד״ר, פרופ׳ and מר |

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
