# 5. Main software components

```mermaid
%%{init: {"themeVariables": {"fontSize": "13px"}}}%%
flowchart TB
  subgraph Browser
    P["Student phone: attend.js, audio_listener.js, chat.js"]
    C["Classroom computer: sample_screen.js, audio_emitter.js"]
    L["Lecturer and admin pages"]
  end
  subgraph Server["Flask app (moodleplus)"]
    BP["Blueprints: thin routes"]
    SV["Services: all logic and permission checks"]
    DB[("SQLite (schema.sql)")]
    BG["Background runners: recordings, AI grading"]
  end
  P --> BP
  C --> BP
  L --> BP
  BP --> SV
  SV --> DB
  SV --> BG
  BG --> W["ffmpeg, and faster-whisper as a backup (local)"]
  BG --> G["Gemini API: transcription, summaries, grading"]
  SV --> GH["GitHub: public projects as a ZIP, their commits and issues"]
  SV --> GA["Google ID token check"]
```

| Component | What it does | Files |
|---|---|---|
| App core | Creates the app, registers the blueprints, reads `.env`, sets the session cookie, handles errors and sign-in state | `__init__.py`, `config.py`, `db.py`, `errors.py`, `security.py` |
| Routes | Read the request, call a service, return a page or JSON. No SQL here | `blueprints/*.py` |
| Users and sign-in | Users, student import, Google token check, sign-up requests | `services/users.py`, `google_auth.py`, `signups.py` |
| Courses and content | Courses, enrollments, course-level permissions, content blocks and files | `services/courses.py`, `content.py` |
| Timetable | The fixed hours of the courses, what users add, hide and colour for themselves, and the day, week, month, year or list that is built from them, with due dates and exams. Lecturers ask for changes in the hours and admins approve | `services/meetings.py`, `timetable.py`, `calendar_settings.py`, `meeting_requests.py`, `static/js/calendar*.js` |
| Other calendars | The timetable as a personal link, a file or one event, and events from a file or a link of another calendar | `services/calendar_export.py`, `services/calendar_import.py` |
| Attendance | Lessons, samples, check-in, manual marks, report and CSV, appeals | `services/attendance.py`, `attendance_appeals.py` |
| Attendance code | Time windows on the server clock, the HMAC code, symbols; playing and decoding the sound | `services/tokens.py`, `static/js/audio_*.js` |
| Chat and polls | Messages, pictures, videos and documents, hiding anonymous senders, reactions, read receipts, polls | `services/chat.py`, `chat_files.py`, `polls.py` |
| Recordings | Upload in pieces, audio extraction, transcription in parts, summary, lesson feedback, background runner | `services/recordings.py`, `recording_uploads.py`, `long_transcription.py`, `transcription.py`, `llm.py` |
| Assignments and grades | Assignments, submissions (also of pairs), grades, appeals, exams, weighted grades, the general average | `services/assignments.py`, `gradebook.py` |
| Submitting code | Finding GitHub links in a document, downloading a project, how it was built (commits, added lines, issues), showing the submitted files with line numbers | `services/submitting.py`, `github.py`, `work_history.py`, `submitted_files.py` |
| AI grading | Review of each submission by the requirements of the assignment, measuring the submitted code, class comparison, copy check, background runner | `services/ai_grading.py`, `ai_review.py`, `code_measures.py` |
| Reading submissions | Text, Word, PowerPoint, PDF, pictures and notebooks; which files of a whole project the AI gets; a list of what wasn't read | `services/documents.py`, `projects.py` |
| Requests | Requests from users to the admins | `services/requests.py` |
| Front end | Templates, JavaScript and CSS; static files are cached and text is sent compressed; formulas inside Hebrew text are shown from left to right; the tab bar of a course turns into a glass lens under the finger (`glass_tabs.js`) | `templates/`, `static/`, `web_speed.py`, `text.py` |
| Signal test page | `/debug/audio`: level bars and the decoded code, to check the signal in a room | `blueprints/debug.py` |

## How the components depend on each other
- Routes depend on services, and services depend on the database connection and on each other, never on Flask. So every rule can be tested without a web server.
- `AttendanceService` gets an `AudioTokenService` and a `TokenClock` in its constructor. `AttendanceReport` and `AttendanceAppealService` are built on top of `AttendanceService` instead of reading the tables again.
- `ChatService` gets an optional `PollService` (`poll_reader`) to attach polls to messages, so the chat doesn't know how votes are counted. In the same way it gets an optional `ChatFiles`, which checks, cleans and saves the files of a message.
- `Timetable` keeps nothing of its own. It reads the hours from `Meetings`, what the user hid from `CalendarSettings`, the exams from `ExamService`, and the due dates and what was submitted from `AssignmentService`.
- `LessonSummarizer`, `LessonFeedbackWriter`, `CourseTermsWriter`, `SubmissionReviewer` and `ClassComparer` all get an `LLMProvider`. `BackgroundJobRunner` also gets a `Transcriber`.
- `SubmittingService` finds the code (typed link or a link in the document) and hands it to `AssignmentService`, which knows nothing about GitHub. The AI grading reads what was saved, so it never goes to GitHub.
- Files go through `FileStore`, so no service builds a path on disk by itself.

## Design decisions
| Decision | Why |
|---|---|
| Layers: thin routes, services with all the logic, SQL only in services | One place for each rule; the services are tested directly, with no HTTP |
| `LLMProvider` and `Transcriber` are abstract classes (Strategy). `GeminiProvider`, `GeminiTranscriber` and `WhisperTranscriber` implement them, and `FallbackTranscriber` joins two transcribers | Gemini or Whisper can be swapped for another model (or a local one) without touching the services, and the tests use fakes |
| The clock is injected (`TokenClock`, or a `clock` function in the assignment, exam and AI grading services) | Time rules (4-second windows, due dates, closing a sample) are tested exactly, with no waiting |
| The attendance code is computed (HMAC of the secret, the sample and the time window), not stored | Nothing to leak from the database, and nothing to clean up |
| Errors are classes (`ServiceError` with `ValidationError`, `NotFound`, `Forbidden`), each with an HTTP status | Services raise a clear message, and one handler in the app turns it into a page or JSON |
| Long jobs (transcription, summaries, AI grading) run in background runners with their own database connection | The upload returns at once, and the page polls for the status |
| A summary waits a few minutes for a good AI model, and the feedback has its own thread | The small model always answers but makes real mistakes, and a new recording doesn't wait behind the feedback |
| A long recording is cut at quiet moments into parts of about five minutes, and each finished part is saved | Memory doesn't grow with the length, several parts run at once, and a restart continues instead of starting over |
| A large file is uploaded in pieces of 8 MB, and the size of the file on the disk says how much arrived | A dropped connection costs one piece at most, and there is no counter that could disagree with the file |
| Code from GitHub is downloaded once, when it is submitted | The grade is for what was submitted. Changes made later don't count, and a deleted project can still be checked |
| The commits, the added lines and the issues of a project are shown to the lecturer as facts, and don't change the suggested grade unless the lecturer asked for it | Many small commits aren't better work, and two students can work together on one computer. Students who knew that commits are counted would only split their work into more of them |
| The AI quotes the line that a deduction is about, and the server looks for the quote in the file | A model often gets line numbers wrong. This way a number that people see is always real, and if the quote isn't there only the file is shown |
| The AI first writes a list of the requirements and where each one is met, and only then the deductions and the grade | When we asked for a grade right away, it praised a real submission and missed what it didn't include. The list also shows the lecturer what the grade is based on |
| The lengths of functions, and how much there is of everything, are counted by our own code and given to the AI | A model can't count, so it called code with a function of 178 lines easy to read |
| A submission is compared to the class only after it was handed in, together with the feedback | Before the due date there is no class to compare to, and a student would make the README longer only to reach the average |
| A submission is put between two random marks in the prompt, sentences written to the checker are also looked for by our own code, and the code is never run | A student can write anything in a submission. The grade shouldn't change because of it, and the server shouldn't be at risk |
| The work of a pair is two submissions that point to each other and share the files | Each student has a grade, an appeal and a page of their own, and everything that was built for one student keeps working |
| Files are read in order of importance until the request is full, and what is left out is written down | A free Gemini request holds about 250,000 tokens. A big project doesn't fit, and the lecturer has to know what the grade is based on |
| The timetable goes to other calendars through a secret link, and not through a connection to the user's Google account | It works the same for Google and for the iPhone, and the site never gets access to anyone's calendar. The price: whoever has the link can see the timetable, so it can be replaced or closed, and Google updates it only every several hours |
| The server opens only links of Google, iCloud and Outlook calendars | If it opened any address that a user writes, it could be used to reach places inside the server's own network |
| A page of the calendar is built each time it is opened, and isn't saved | An hour or a due date that changed is right for everyone at once, and there is no second copy to keep up to date |
| The server draws every page of the calendar as HTML. The browser only asks for the pages on both sides ahead of time, and moves them | The next day is already there when the finger moves, and there is one place that knows how a day looks. A link to a date works too |
| A calendar is grey until its user chooses a colour | On the rest of the site a colour means that something waits for you or is wrong. Whoever finds colours helpful here chooses them, and nobody else sees it |
| A course counts in the general average only when its final grade is complete | A grade that is still missing parts keeps changing, and one good quiz would look like the average of a whole degree |
| The server opens every picture of the chat and saves it again (Pillow) | A phone writes inside a picture where it was taken. This removes it, makes the picture smaller, and refuses a file that only pretends to be a picture |
| Videos of the chat are copied into a new file and not converted (PyAV) | The location is removed here too, and it takes a moment and not minutes. The price: a format that the browser of the viewer doesn't know can only be downloaded |
| Files in the chat are limited for one message, for one person in a day and for a whole course, and never take the last free space on the disk | A busy chat can't fill the server and stop recordings and submissions. Whoever passes a limit sees a short message, and the rest don't need to know about it |
| The glass lens of the tab bar is drawn with WebGL, and only while a finger is on the bar | A web page on an iPhone can't bend what is behind an element, so for that moment the tabs are drawn on a canvas. At rest the bar is plain HTML. Without WebGL, or for a user who asked for less motion, a simple pill follows the finger |
| Anonymity is applied on the server (`SenderMask`) | The sender's name never reaches the browser of someone who isn't allowed to see it |
