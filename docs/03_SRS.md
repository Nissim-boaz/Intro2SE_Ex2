# 3. Software Requirements Specification (SRS)

## 1. Introduction
Moodle+ is a web app for teaching in class. It has three roles: admin, lecturer and student. The interface is in Hebrew, right to left, and designed for phones first.

## 2. Overall description
- A Flask server (Python 3.12+) with SQLite. Pages are rendered on the server, with plain JavaScript in the browser.
- External services: Google sign-in and Google Gemini. ffmpeg and faster-whisper run on the server machine.
- The phone microphone needs HTTPS.

| Role | Can |
|---|---|
| Admin | Manage users, courses and enrollments; import students from CSV or XLSX; approve sign-up requests; write the fixed hours of courses and approve what lecturers ask to change in them; answer requests; see who sent an anonymous message; everything a lecturer can do |
| Lecturer (in their courses) | Edit course content; ask for changes in the fixed hours of the course; open attendance samples and mark attendance; manage assignments, exams and grades; upload recordings; create polls; pin messages and lock the chat |
| Student (in their courses) | View content; check in; submit assignments; appeal grades and attendance; chat and send files; vote; see their calendar and a general average |

### Assumptions and constraints
- Every student has a smartphone with a working microphone and a modern browser, and a Google account.
- Students don't share Google accounts (see the [SoW](02_SoW.md)). This is what stops one student from checking in for another.
- The classroom computer has a speaker (built in or external) that can reach the back of the room.
- The server runs on one machine (the lecturer's computer), reachable over HTTPS through Tailscale Funnel. There is one SQLite file and no replication.
- A class is up to about 100 students, and a lesson has at most 5 attendance samples.
- AI features need a Gemini API key and an internet connection. Everything else works on the local machine. Without Gemini, recordings are transcribed locally with faster-whisper, more slowly.

## 3. Functional requirements

**Accounts**
- FR-1 Users sign in with Google. The server checks the ID token: signature, audience, expiry and a verified email. Anyone not in the users table is refused.
- FR-2 Someone who isn't listed can send a sign-up request (name, email, student or lecturer), and an admin approves or rejects it.
- FR-3 Users can send requests to the admins and follow their status. Closed requests are deleted after 7 days.

**Attendance (main feature)**
- FR-4 The lecturer opens a sample for a lesson number. A lesson has up to 5 samples, and a sample is open for 2 minutes by default.
- FR-5 The classroom computer plays a short chime, then a 17.2 to 19.5 kHz signal that carries a code. The code changes every 4 seconds on the server's clock.
- FR-6 The check-in button appears on the student's course page without a refresh. The phone listens for up to 10 seconds, decodes the code and sends only the code.
- FR-7 The server accepts the current code and the one before it, so a code is valid for at most 8 seconds. A valid code that arrives up to 4 seconds after the sample closes still counts.
- FR-8 After 5 wrong codes, the student can't check in to that sample.
- FR-9 The projected sample screen shows the time left and the names of the students who checked in, updated live.
- FR-10 The lecturer can mark a student present by hand and can cancel any record. Manual marks are labeled in the report.
- FR-11 A student sees their own attendance and can appeal once for a closed sample they missed. The lecturer accepts (the student is marked present) or rejects, with an optional reply.
- FR-12 The lesson report shows students by samples with a percentage per student, and exports to a CSV that opens correctly in Excel.

**Comments and polls**
- FR-13 Each course has one chat: replies, reactions (one per user per message), deleting your own messages, read receipts and search.
- FR-14 A message can be sent anonymously. The name is hidden from everyone, including the lecturer, and only the admin can see it. The hiding is done on the server.
- FR-15 The lecturer and the admin can pin up to 3 messages and can lock the chat, so only they can write.
- FR-16 The lecturer creates a poll in the chat, anonymous by default or open. Everyone in the course except its creator can vote once and change the vote. Results update every 2.5 seconds.
- FR-31 Everyone in the course can send pictures, videos and documents in the chat, with text or without it, and can also take a picture or film a video directly from the chat on a phone or a computer. Pictures and videos show inside the message and open on the whole screen, a PDF opens in the browser, and other documents are downloaded. Only people in the course can open them. Large pictures are made smaller, and the place and the phone that are written inside a picture or a video are removed. There are limits on the types, the size and the number of files, and whoever passes one sees a short message. Deleting a message deletes its files, and in an anonymous message the name of the file isn't kept.
- FR-35 Choosing a message (a long press on a phone, the arrow in its corner on a computer) opens the emoji row and a menu: reply, copy, star, pin, details, choose and delete. Several messages can be chosen together and copied, starred or deleted.

**Recordings**
- FR-17 The lecturer uploads audio or video, up to 8 GB, and sees the progress. An upload that was cut off continues from the same place. In the background, the server transcribes it and the AI writes a summary, key points and chapters with times. If only the backup model could answer, the lecturer sees a note and can ask for a new summary.
- FR-18 A new recording is a draft. The lecturer can edit it and then publishes it. Students get a player with chapters, the summary and the transcript.
- FR-19 The lecturer who uploaded a recording can ask for private feedback on the lesson, with a quote and a time for each comment. Nobody else sees it.

**Assignments and grades**
- FR-20 The lecturer publishes an assignment with instructions, a due date and an optional file. A student submits a file, and in an assignment that allows it also code from GitHub (FR-25), and can replace them until grades are published. Late submissions are allowed and marked.
- FR-21 Grades are 0 to 100, with a note for the student. They stay hidden until the lecturer publishes them to everyone at once. A student can appeal each grade once.
- FR-22 The lecturer can add a solution file. It can be published only after the due date, and publishing it closes submission.
- FR-23 AI review: the AI reads the whole submission, with all the code of a project, its documents and its diagrams. It only reads the code and never runs it. It goes over the assignment requirement by requirement, and the lecturer sees the list, with where each one was found or what is missing. For each submission there is a suggested grade, a reason, feedback with the point deductions, and a note relative to the class (no names), also from what the site counts by itself, like a README much shorter than usual. The note doesn't take off points. A local text comparison flags submissions that look copied, for the lecturer only. The lecturer approves each suggestion or all of them. Students see nothing before grades are published.
- FR-24 Exams and quizzes, with grades entered by hand or imported from CSV or XLSX. Each assignment, exam and quiz can have a weight, up to 100% in total. The student sees a weighted grade so far, and the lecturer sees a class table and can export it.
- FR-32 General average: when grades for all the parts of a course are published (100% together), the course has a final grade, and from then on it counts in the student's average on the home page. Before the first final grade there is no average. Courses count by their credits if the admin wrote them for all of these courses, and otherwise they all count the same. Only the student sees it. On the home page the average and the final grades are covered until the student presses to see them, because other people may be looking at the screen.
- FR-37 Every user can take the card of a course off their own home page and bring it back. It changes nothing in the course, and a hidden course still counts in the average.
- FR-25 Code from GitHub: the lecturer chooses for each assignment if it can be submitted, and without it only a file is taken. The student submits a link to a public project, with a file or without one. The link can be typed, or written inside the submitted document (Word, PowerPoint, PDF or text). The server downloads the code when it is submitted and shows which version it is, so later changes on GitHub don't count. If the link doesn't open, the student is told at once.
- FR-26 Work in pairs, if the lecturer allows it: one student submits and chooses the partner, and the submission shows for both. A pair is checked once, isn't flagged as copying from each other, and can get the same grade in one step. A student who already submitted can't be added to someone else's work without choosing them back.
- FR-27 Every deduction says where it is: the file and the line, or the page of a PDF. The place is a link to the submitted code on the site, with line numbers. The AI quotes the line and the server finds it in the file, so a line that doesn't exist is never shown.
- FR-28 The lecturer sees what the AI didn't read (files that are too big, or of a type it can't read), and which suggestions the simplest model wrote, and can have those checked again.
- FR-29 Text in a submission that is written to the checker, like "ignore your instructions" or "give me 100", doesn't change the grade, and the lecturer gets an alert with the sentence and its place.
- FR-30 How a project was built: for code from GitHub the lecturer sees the commits (how many, on which days and by whom), how many lines each commit added and what part of them each account wrote, the issues and the pull requests, up to the submitted version, and a remark about what is special (everything or most of the code in one commit, all the work of a pair from one account, people who didn't submit). Lines are counted in code and written documents, without libraries, data files and notebooks. Students don't see it, and it isn't a grade. The AI uses it only if the assignment or the lecturer's notes talk about the way of working. If GitHub doesn't answer, the submission is still accepted and the lecturer can read it later.

**Timetable**
- FR-33 Only an admin writes, changes and deletes the fixed hours of a course (lectures, tutorials, labs and office hours). A lecturer of the course asks for a change, and an admin approves it, corrects it or refuses with an answer. The hours show on the course page and in the calendar of everyone in the course, by day, week (Sunday to Saturday), month or year, together with the due dates and the exams. A student also sees there what was already submitted.
- FR-34 Users can add events of their own to their calendar, like work, a holiday or a course that isn't on the site, and only they see them. An event has hours or takes whole days, can have a place and notes, and can repeat every day, week, two weeks, month or year, with a last day or without one. Users can also hide hours that aren't theirs, like those of another tutorial group, and bring them back later.
- FR-36 Other calendars: users can make a personal link that Google Calendar or the iPhone's calendar reads again and again, download the timetable as a file, or add one event. The link works without signing in, has no grades and no submissions, and can be replaced or closed. In the other direction, users import events from a calendar file or from the link of a Google, iCloud or Outlook calendar. Only they see these events, importing again updates them, and all of them can be removed together.
- FR-38 The calendar works like the one on an iPhone. On a phone, a finger sideways moves to the next day, week, month or year, holding an empty hour adds an event there, holding an event of the user's own lets them drag it to another time or make it longer, and two fingers make the hours taller. With a mouse the same is done by a click and by dragging. There is a list of the coming days and a search in names, places and notes. Every calendar (a course, the user's own, what was imported) can be hidden or get a colour, for this user only. It opens in the view that was used last.

## 4. Non-functional requirements
- NFR-1 Usability: simple and phone first; checking in is one tap, and a student's name appears on the projected screen within about 10 seconds of the tap (up to 10 seconds of listening, then one request).
- NFR-2 Security: codes are never stored; all permission checks are on the server; the session cookie is `Secure` over HTTPS.
- NFR-3 Privacy: the phone sends only the decoded number, never audio; anonymous senders are removed before the data reaches the browser; the repository holds no real student data; the location is removed from pictures and videos in the chat; the camera and the microphone are on only while the camera window of the chat is open or while checking in; ID numbers are taken out of the text of a submission before it is sent to the AI, and the name of a single submitted file isn't sent.
- NFR-4 Reliability: a long recording is transcribed in parts, and after a failure or a restart only the missing parts are transcribed; if a summary fails, the transcript is kept and a retry runs only the summary; the lecturer can always mark attendance by hand.
- NFR-5 Maintainability: routes only call services; all rules live in the services layer, which is tested with fakes.
- NFR-6 Setup: `pip install -r requirements.txt`, settings in `.env`, `python run.py`.
- NFR-7 Freshness: pages refresh by polling, so no sockets are needed. The projected sample screen asks the server every second, and the chat and poll results every 2.5 seconds.
- NFR-8 Language: the whole interface is in Hebrew, right to left. Technical terms and code stay in English.

## 5. Data
All tables are in `moodleplus/schema.sql`:
- Users and access: `users`, `signup_requests`, `app_settings`, `requests`, `request_messages`
- Courses: `courses`, `enrollments`, `hidden_courses`, `content_blocks`
- Timetable: `meetings`, `hidden_meetings`, `meeting_requests`, `calendar_settings`, `calendar_links`
- Attendance: `lessons`, `attendance_samples`, `attendance_records`, `attendance_attempts`, `attendance_appeals`
- Chat and polls: `messages`, `message_files`, `message_reactions`, `message_reads`, `message_stars`, `chat_themes`, `polls`, `poll_options`, `poll_votes`
- Recordings: `recordings`
- Assignments and grades: `assignments`, `submissions`, `assignment_zeros`, `exams`, `exam_grades`

## 6. Traceability
How each feature in the brief maps to the requirements, the use cases and the tests.

| Feature in the brief | Requirements | Use cases | Tests |
|---|---|---|---|
| 1. Attendance and a spreadsheet (main) | FR-4 to FR-12 | UC-1, UC-2, UC-7, UC-8 | `test_tokens.py`, `test_attendance.py`, `test_attendance_appeals.py`, and the sound check in a room |
| 2. Comments and suggestions | FR-13 to FR-15, FR-31, FR-35, FR-3 | UC-3 | `test_chat.py`, `test_chat_files.py`, `test_chat_personal.py`, `test_requests.py` |
| 3. On-the-spot polls | FR-16 | UC-4, UC-9 | `test_polls.py` |
| 4. Summary of a lesson recording | FR-17 to FR-19 | UC-6, UC-10 | `test_recordings.py`, `test_long_recordings.py`, `test_lesson_texts.py`, and real recordings through Whisper and Gemini |
| 5. AI review of homework with a class comparison | FR-20 to FR-23, FR-25 to FR-30 | UC-5, UC-11 | `test_ai_grading.py`, `test_ai_review.py`, `test_code_measures.py`, `test_projects.py`, `test_github.py`, `test_work_history.py`, `test_submitting.py`, `test_code_pages.py`, `test_assignments.py`, and a real submission through Gemini |
| Sign-in and access (supporting) | FR-1, FR-2 | UC-12 | `test_google_signin.py`, `test_signups.py`, `test_permissions.py` |
| Gradebook (beyond the brief) | FR-24, FR-32, FR-37 | UC-5 | `test_gradebook.py`, `test_average.py`, `test_home_page.py` |
| Timetable (beyond the brief) | FR-33, FR-34, FR-36, FR-38 | UC-13 | `test_timetable.py`, `test_calendars.py` |
