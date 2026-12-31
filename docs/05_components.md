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
  SV --> GA["Google ID token check"]
```

| Component | What it does | Files |
|---|---|---|
| App core | Creates the app, registers the blueprints, reads `.env`, sets the session cookie, handles errors and sign-in state | `__init__.py`, `config.py`, `db.py`, `errors.py`, `security.py` |
| Routes | Read the request, call a service, return a page or JSON. No SQL here | `blueprints/*.py` |
| Users and sign-in | Users, student import, Google token check, sign-up requests | `services/users.py`, `google_auth.py`, `signups.py` |
| Courses and content | Courses, enrollments, course-level permissions, content blocks and files | `services/courses.py`, `content.py` |
| Attendance | Lessons, samples, check-in, manual marks, report and CSV, appeals | `services/attendance.py`, `attendance_appeals.py` |
| Attendance code | Time windows on the server clock, the HMAC code, symbols; playing and decoding the sound | `services/tokens.py`, `static/js/audio_*.js` |
| Chat and polls | Messages, hiding anonymous senders, reactions, read receipts, polls | `services/chat.py`, `polls.py` |
| Recordings | Upload in pieces, audio extraction, transcription in parts, summary, lesson feedback, background runner | `services/recordings.py`, `recording_uploads.py`, `long_transcription.py`, `transcription.py`, `llm.py` |
| Assignments and grades | Assignments, submissions, grades, appeals, exams, weighted grades | `services/assignments.py`, `gradebook.py` |
| AI grading | Review of each submission, class comparison, copy check, background runner | `services/ai_grading.py`, `documents.py` |
| Requests | Requests from users to the admins | `services/requests.py` |
| Front end | Templates, JavaScript and CSS; static files are cached and text is sent compressed; formulas inside Hebrew text are shown from left to right | `templates/`, `static/`, `web_speed.py`, `text.py` |
| Signal test page | `/debug/audio`: level bars and the decoded code, to check the signal in a room | `blueprints/debug.py` |

## How the components depend on each other
- Routes depend on services, and services depend on the database connection and on each other, never on Flask. So every rule can be tested without a web server.
- `AttendanceService` gets an `AudioTokenService` and a `TokenClock` in its constructor. `AttendanceReport` and `AttendanceAppealService` are built on top of `AttendanceService` instead of reading the tables again.
- `ChatService` gets an optional `PollService` (`poll_reader`) to attach polls to messages, so the chat doesn't know how votes are counted.
- `LessonSummarizer`, `LessonFeedbackWriter`, `CourseTermsWriter`, `SubmissionReviewer` and `ClassComparer` all get an `LLMProvider`. `BackgroundJobRunner` also gets a `Transcriber`.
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
| Anonymity is applied on the server (`SenderMask`) | The sender's name never reaches the browser of someone who isn't allowed to see it |
