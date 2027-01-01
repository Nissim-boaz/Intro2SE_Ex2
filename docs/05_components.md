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
| Attendance | Lessons, samples, check-in, manual marks, report and CSV, appeals | `services/attendance.py`, `attendance_appeals.py` |
| Attendance code | Time windows on the server clock, the HMAC code, symbols; playing and decoding the sound | `services/tokens.py`, `static/js/audio_*.js` |
| Chat and polls | Messages, hiding anonymous senders, reactions, read receipts, polls | `services/chat.py`, `polls.py` |
| Recordings | Upload in pieces, audio extraction, transcription in parts, summary, lesson feedback, background runner | `services/recordings.py`, `recording_uploads.py`, `long_transcription.py`, `transcription.py`, `llm.py` |
| Assignments and grades | Assignments, submissions (also of pairs), grades, appeals, exams, weighted grades | `services/assignments.py`, `gradebook.py` |
| Submitting code | Finding GitHub links in a document, downloading a project, how it was built (commits, added lines, issues), showing the submitted files with line numbers | `services/submitting.py`, `github.py`, `work_history.py`, `submitted_files.py` |
| AI grading | Review of each submission by the requirements of the assignment, measuring the submitted code, class comparison, copy check, background runner | `services/ai_grading.py`, `ai_review.py`, `code_measures.py` |
| Reading submissions | Text, Word, PowerPoint, PDF, pictures and notebooks; which files of a whole project the AI gets; a list of what wasn't read | `services/documents.py`, `projects.py` |
| Requests | Requests from users to the admins | `services/requests.py` |
| Front end | Templates, JavaScript and CSS; static files are cached and text is sent compressed; formulas inside Hebrew text are shown from left to right | `templates/`, `static/`, `web_speed.py`, `text.py` |
| Signal test page | `/debug/audio`: level bars and the decoded code, to check the signal in a room | `blueprints/debug.py` |

## How the components depend on each other
- Routes depend on services, and services depend on the database connection and on each other, never on Flask. So every rule can be tested without a web server.
- `AttendanceService` gets an `AudioTokenService` and a `TokenClock` in its constructor. `AttendanceReport` and `AttendanceAppealService` are built on top of `AttendanceService` instead of reading the tables again.
- `ChatService` gets an optional `PollService` (`poll_reader`) to attach polls to messages, so the chat doesn't know how votes are counted.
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
| Anonymity is applied on the server (`SenderMask`) | The sender's name never reaches the browser of someone who isn't allowed to see it |
