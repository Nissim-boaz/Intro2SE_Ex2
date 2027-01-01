# 6. Class diagrams and sequence diagrams

The classes are in `moodleplus/services/`. Each diagram shows the main public methods; small helpers are left out.

## Class diagrams

### Attendance
```mermaid
%%{init: {"themeVariables": {"fontSize": "13px"}}}%%
classDiagram
  class ServiceError
  class SampleLimitReached
  class SampleClosed
  class AlreadyCheckedIn
  class WrongCode
  class TooManyAttempts
  ServiceError <|-- SampleLimitReached
  ServiceError <|-- SampleClosed
  ServiceError <|-- AlreadyCheckedIn
  ServiceError <|-- WrongCode
  ServiceError <|-- TooManyAttempts

  class TokenClock {
    +now() float
    +window(at) int
    +seconds_left(at) float
  }
  class AudioTokenService {
    +max_age_seconds() int
    +code(sample_id, window) int
    +symbols(code) list
    +decode(symbols) int
    +verify(sample_id, code, at) bool
  }
  class Lesson {
    +id
    +course_id
    +number
  }
  class Sample {
    +id
    +lesson_id
    +seq
    +opened_at
    +closes_at
    +is_open(at) bool
    +seconds_left(at) int
  }
  class Record {
    +id
    +sample_id
    +student_id
    +method
    +manual() bool
    +label() str
  }
  class AttendanceService {
    +open_sample(course_id, lesson_number, duration_seconds, opened_by) Sample
    +close_sample(sample_id)
    +check_in(sample_id, student, audio_code) Record
    +mark_manual(sample_id, student_id, by) Record
    +remove_record(record_id)
    +attendees(sample_id) list
    +attempts_left(sample_id, student_id) int
  }
  class AttendanceReport {
    +build(lesson_id, students) tuple
    +to_csv(lesson, students) bytes
  }
  class AttendanceAppealService {
    +history(course_id, student_id) list
    +appeal(sample_id, student, text) AttendanceAppeal
    +resolve(appeal_id, lecturer, accept, reply) AttendanceAppeal
  }
  AudioTokenService --> TokenClock
  AttendanceService --> AudioTokenService : verify the code
  AttendanceService --> TokenClock
  AttendanceService ..> Sample
  AttendanceService ..> Record
  AttendanceService ..> ServiceError : raises
  Lesson "1" o-- "1..5" Sample
  Sample "1" o-- "*" Record
  AttendanceReport --> AttendanceService
  AttendanceAppealService --> AttendanceService : accept marks present
```

### Chat and polls
```mermaid
%%{init: {"themeVariables": {"fontSize": "13px"}}}%%
classDiagram
  class ChatService {
    +send(course_id, sender, body, reply_to_id, anonymous, poll_id, uploads) int
    +list_messages(course_id, viewer, since) list
    +delete(message_id, user)
    +set_pinned(message_id, pinned)
    +set_locked(course_id, locked)
    +search(course_id, viewer, query) list
  }
  class SenderMask {
    +name_for(viewer, sender_id, sender_name, anonymous) str
    +reveals_identity(viewer, anonymous) bool
  }
  class ReactionService {
    +toggle(message_id, user, emoji) str
    +who(message_id) list
  }
  class ReadReceiptService {
    +mark_read(course_id, user, up_to_id) int
    +unread_count(course_id, user) int
    +info(message_id, viewer) dict
  }
  class PollService {
    +create(course_id, creator, question, options, anonymous) int
    +vote(poll_id, user, option_id)
    +results(poll_id, viewer) dict
  }
  class ChatFiles {
    +save(course_id, sender, uploads, anonymous) list
    +attach(message_id, saved)
    +of(message_ids) dict
    +get(message_id, file_id) ChatFile
    +remove(paths)
  }
  ChatService --> SenderMask : hides anonymous senders
  ChatService --> ChatFiles : pictures, videos and documents
  ChatService --> PollService : poll results inside messages
  PollService ..> ChatService : a poll is posted as a message
```

### Recordings
```mermaid
%%{init: {"themeVariables": {"fontSize": "13px"}}}%%
classDiagram
  class RecordingService {
    +create(course_id, title, filename, mime, upload, uploaded_by) Recording
    +process(recording_id, transcriber, summarizer, splitter, terms_writer) Recording
    +progress(recording_id) int
    +retry(recording_id)
    +rewrite_summary(recording_id)
    +set_published(recording_id, published)
    +update_details(recording_id, title, summary, key_points, chapters) Recording
    +update_transcript(recording_id, texts) Recording
    +request_feedback(recording_id) int
    +write_feedback(recording_id, writer, job) Recording
  }
  class BackgroundJobRunner {
    +start()
    +enqueue(recording_id)
    +enqueue_feedback(recording_id, job)
  }
  class Transcriber {
    <<abstract>>
    +transcribe(media_path, hint) list
  }
  class GeminiTranscriber
  class WhisperTranscriber
  class FallbackTranscriber
  class AudioExtractor {
    +extract(media_path, out_dir) str
    +compress(media_path, out_dir) str
  }
  class AudioSplitter {
    +plan(wav_path) list
    +cut(wav_path, chunk, out_dir) str
  }
  class ChunkedTranscription {
    +run(media_path, hint, saved, on_plan, on_part) list
  }
  class RecordingUploads {
    +start(course_id, user_id, title, filename, mime, size, modified) Upload
    +write(token, user_id, at, length, stream) int
    +finish(token, user_id, recordings) Recording
    +cancel(token, user_id)
  }
  class LLMProvider {
    <<abstract>>
    +generate_json(prompt) dict
  }
  class GeminiProvider
  class LessonSummarizer {
    +summarize(segments, course) LessonSummary
  }
  class LessonFeedbackWriter {
    +write(segments, course) LessonFeedback
  }
  class CourseTermsWriter {
    +write(name, description) list
  }
  Transcriber <|-- GeminiTranscriber
  Transcriber <|-- WhisperTranscriber
  Transcriber <|-- FallbackTranscriber
  FallbackTranscriber --> Transcriber : main and backup
  RecordingUploads ..> RecordingService : a finished upload
  RecordingService ..> ChunkedTranscription : creates
  ChunkedTranscription --> Transcriber
  ChunkedTranscription --> AudioSplitter
  LLMProvider <|-- GeminiProvider
  WhisperTranscriber --> AudioExtractor : ffmpeg
  BackgroundJobRunner --> RecordingService
  BackgroundJobRunner --> Transcriber
  BackgroundJobRunner ..> LessonSummarizer : creates
  BackgroundJobRunner ..> LessonFeedbackWriter : creates
  BackgroundJobRunner ..> CourseTermsWriter : creates
  RecordingService ..> Transcriber
  RecordingService ..> LessonSummarizer
  RecordingService ..> CourseTermsWriter
  LessonSummarizer --> LLMProvider
  LessonFeedbackWriter --> LLMProvider
  CourseTermsWriter --> LLMProvider
```

### Assignments, grades and AI grading
```mermaid
%%{init: {"themeVariables": {"fontSize": "13px"}}}%%
classDiagram
  class AssignmentService {
    +create(course_id, title, description, due) Assignment
    +submit(assignment_id, student, file_name, upload, code, partner_id) Submission
    +grade(submission_id, grade, feedback, with_partner) Submission
    +set_grades_published(assignment_id, published)
    +appeal(submission_id, student, text) Submission
    +resolve_appeal(submission_id, accept, reply, new_grade) Submission
    +set_solution_published(assignment_id, published)
  }
  class Assignment {
    +id
    +title
    +due_at
    +weight
    +grades_published
    +solution_published
    +allow_pairs
    +allow_github
  }
  class Submission {
    +id
    +student_id
    +partner_id
    +file_name
    +repos
    +history
    +submitted_at
    +grade
    +appeal_status
    +ai_grade
    +ai_deductions
    +ai_checks
  }
  class Deduction {
    +points
    +reason
    +file
    +line
    +page
  }
  class Check {
    +what
    +found
    +missing
  }
  class SubmittingService {
    +submit(assignment_id, student, file_name, upload, link, partner_id) tuple
    +read_history(submission_id) Submission
  }
  class GitHub {
    +fetch(link) Snapshot
    +history(repo, until) WorkHistory
  }
  class WorkHistory {
    +commits
    +issues
    +pulls
    +people
    +shares
    +bars
    +remarks(students) list
    +for_checker() str
  }
  class ExamService {
    +create(course_id, title, kind, held_on, weight) Exam
    +save_grades(exam_id, changes) int
    +import_file(exam_id, filename, data) ImportReport
    +set_published(exam_id, published) int
    +appeal(grade_id, student, text) ExamGrade
  }
  class Gradebook {
    +set_weights(course_id, weights) float
    +for_student(course_id, student_id) GradeRow
    +average(student, courses) Average
    +table(course_id) tuple
    +to_csv(course_id) bytes
  }
  class AIGradingService {
    +save_settings(assignment_id, guidelines, file_name, upload)
    +request(assignment_id, redo, weak_only) int
    +cancel(assignment_id)
    +run(assignment_id, job, provider)
    +approve(submission_id)
    +approve_all(assignment_id) int
  }
  class AIGradingRunner {
    +start()
    +enqueue(assignment_id, job)
  }
  class SubmissionReviewer {
    +review(assignment, guidelines, solution, submission) Review
  }
  class Places {
    +of(file, quote, page) Place
    +find(quote, file, page) Place
  }
  class Document {
    +parts
    +blobs
    +links
    +missed
  }
  class ProjectReader {
    +read() Document
  }
  class ClassComparer {
    +compare(assignment, works) dict
  }
  class LLMProvider {
    <<abstract>>
    +generate_json(prompt, files) dict
  }
  Assignment "1" o-- "*" Submission
  Submission "1" *-- "*" Deduction
  Submission "1" *-- "*" Check
  Submission "1" *-- "*" WorkHistory
  AssignmentService ..> Assignment
  AssignmentService ..> Submission
  SubmittingService --> AssignmentService
  SubmittingService --> GitHub
  GitHub ..> WorkHistory
  AIGradingService --> AssignmentService
  AIGradingService ..> SubmissionReviewer : one per run
  AIGradingService ..> ClassComparer : once per run
  AIGradingService ..> Document : reads each submission
  ProjectReader ..> Document
  SubmissionReviewer ..> Places : checks every quote
  SubmissionReviewer --> LLMProvider
  ClassComparer --> LLMProvider
  AIGradingRunner --> AIGradingService
```
`Gradebook` reads the published assignment and exam grades straight from the database, so it doesn't depend on the other two services. `ProjectReader` is used only when a submission is a whole project (a ZIP, or code from GitHub). A single file is read by the function `read_document`.

### Users and courses
```mermaid
%%{init: {"themeVariables": {"fontSize": "13px"}}}%%
classDiagram
  class UserService {
    +create(email, name, role) User
    +find_by_email(email) User
    +update(user_id, name, role, email) User
    +ensure_admin(email) User
  }
  class StudentImporter {
    +read_rows(filename, data) list
    +import_file(filename, data) ImportResult
  }
  class SignupService {
    +submit(name, email, role) SignupRequest
    +approve(request_id, role) User
    +reject(request_id)
  }
  class GoogleTokenVerifier {
    +verify(credential) dict
  }
  class CourseService {
    +create(name, code, description, credits) Course
  }
  class EnrollmentService {
    +enroll(course_id, user)
    +role_in(course_id, user) str
    +require_member(course_id, user) str
    +require_manager(course_id, user)
    +set_hidden(course_id, user, hidden)
  }
  class ContentService {
    +add(course_id, kind, title, body, url, file_name, file_data) ContentBlock
    +move(block_id, direction)
  }
  class FileStore {
    +save(folder, filename, data) str
    +path(rel) Path
  }
  StudentImporter --> UserService
  SignupService --> UserService
  ContentService --> FileStore
```

### Timetable
```mermaid
%%{init: {"themeVariables": {"fontSize": "13px"}}}%%
classDiagram
  class Meeting {
    +id
    +course_id
    +kind
    +weekday
    +starts
    +ends
    +place
    +notes
    +first_on
    +last_on
    +repeat
    +is_own() bool
    +is_on(day) bool
  }
  class Meetings {
    +of_course(course_id) list
    +of_user(user) tuple
    +add_to_course(course_id, kind, weekday, starts, ends, place) Meeting
    +add_own(user, fields) Meeting
    +move(meeting_id, was, on, starts, ends) Meeting
    +set_hidden(user, meeting_id, hidden) Meeting
  }
  class CalendarSettings {
    +of_user(user) list
    +show(user, calendar, shown)
    +paint(user, calendar, color)
  }
  class MeetingRequests {
    +ask(course_id, user, action, meeting_id) MeetingRequest
    +approve(id)
    +reject(id, answer)
  }
  class CalendarExport {
    +everything(user) bytes
    +one(user, kind, id) Event
    +new_token(user) str
  }
  class CalendarImport {
    +add(user, data) int
    +clear(user)
  }
  class Timetable {
    +day(user, day) OneDay
    +week(user, day) Week
    +month(user, day) Month
    +year(user, day) Year
    +upcoming(user, day) Listing
    +search(user, text) Listing
  }
  class Page {
    +days
    +focus
    +bars() list
  }
  class OneDay
  class Week
  class Month {
    +rows() list
  }
  class Year {
    +months() list
  }
  class Listing
  class Day {
    +date
    +slots
    +dues
    +all_day
  }
  class Slot {
    +meeting
    +top
    +length
    +lane
  }
  class Due {
    +course
    +assignment
    +submission
    +exam
  }
  Meetings ..> Meeting
  Timetable --> Meetings : hours
  Timetable --> AssignmentService : due dates and submissions
  Timetable ..> ExamService : exams
  Timetable --> CalendarSettings : what is hidden
  Timetable ..> Page : builds
  Page <|-- OneDay
  OneDay <|-- Week
  Page <|-- Month
  Page <|-- Year
  Page <|-- Listing
  MeetingRequests --> Meetings : changes after approval
  CalendarExport --> Meetings : hours
  CalendarExport --> AssignmentService : due dates
  CalendarExport --> CalendarSettings : what is hidden
  CalendarImport ..> Meeting : adds
  Page "1" *-- "*" Day
  Day "1" *-- "*" Slot
  Day "1" *-- "*" Due
  Slot --> Meeting
```
A meeting belongs to a course, or to the one user who added it. `of_user` returns two lists: what the user sees, and what the user chose to hide. `OneDay` and `Month` are built from the same `Day` as `Week`.

## Sequence diagrams

### Attendance check-in (main feature)
```mermaid
%%{init: {"themeVariables": {"fontSize": "13px"}}}%%
sequenceDiagram
  actor L as Lecturer
  participant PC as Classroom computer
  participant S as Server (AttendanceService, AudioTokenService)
  actor St as Student phone
  L->>S: open_sample(course, lesson number, duration)
  S-->>L: Sample, and the sample screen opens
  L->>PC: press start
  PC->>PC: play the chime
  loop every second
    PC->>S: GET live (code, time left, names)
    S-->>PC: code for the current 4-second window
    PC->>PC: play the code at 17.2 to 19.5 kHz
  end
  loop every 3 seconds
    St->>S: GET attendance panel
    S-->>St: a sample is open, show the check-in button
  end
  St->>St: tap, microphone, listen up to 10 s, decode
  St->>S: POST attend(sample_id, code)
  S->>S: check_in: sample open? already checked in? attempts left?
  S->>S: verify(code) against the current and previous window
  alt valid code
    S->>S: save Record (method audio)
    S-->>St: checked in
    Note over PC,S: the next live poll shows the student's name
  else wrong or old code
    S->>S: count a wrong attempt (locked after 5)
    S-->>St: error, try again
  end
```

### Attendance appeal and report
```mermaid
%%{init: {"themeVariables": {"fontSize": "13px"}}}%%
sequenceDiagram
  actor St as Student
  actor L as Lecturer
  participant S as Server (AttendanceAppealService, AttendanceService)
  St->>S: appeal(sample_id, text), after the sample closed
  S-->>St: waiting for the lecturer
  L->>S: open the lesson report
  S-->>L: students by samples, and open appeals
  alt accept
    L->>S: resolve(appeal, accept)
    S->>S: mark_manual(sample, student)
  else reject
    L->>S: resolve(appeal, reject, optional reply)
  end
  L->>S: export CSV
  S-->>L: CSV that opens in Excel
```

### Recording: upload to summary
```mermaid
%%{init: {"themeVariables": {"fontSize": "13px"}}}%%
sequenceDiagram
  actor L as Lecturer
  participant S as RecordingService
  participant R as BackgroundJobRunner
  participant T as Transcriber (Gemini, or Whisper)
  participant G as CourseTermsWriter, LessonSummarizer (Gemini)
  L->>S: the file in pieces, then a draft with status uploaded
  S->>R: enqueue(recording_id)
  R->>S: process(recording_id, transcriber, summarizer)
  S->>G: the terms of the course
  G-->>S: up to 80 terms, or none if it is busy
  S->>S: ffmpeg extracts the audio, cut at quiet moments
  loop each part of about 5 minutes, up to 4 at once
    S->>T: transcribe(part, terms)
    T-->>S: segments with times
    S->>S: save the part
  end
  S->>G: summarize(segments)
  alt success
    G-->>S: summary, key points, chapters
    S->>S: status ready
  else failure
    S->>S: keep the transcript, status failed
    Note over L,S: a retry runs only the summary
  end
  L->>S: edit, then set_published(true)
  S-->>L: students can see it
```

### Submitting code from GitHub
In an assignment that allows it. In the others only the file is saved.
```mermaid
%%{init: {"themeVariables": {"fontSize": "13px"}}}%%
sequenceDiagram
  actor St as Student
  participant S as SubmittingService
  participant H as GitHub
  participant SV as AssignmentService
  St->>S: submit(report.docx, partner)
  S->>S: links_in_document(report.docx) finds the link
  S->>H: fetch(link)
  alt the project opens
    H-->>S: the code as a ZIP, with the number of the version
    S->>H: history(repo, now)
    H-->>S: the commits, issues and pull requests (or nothing, and the submission goes on)
  else private, or a mistake in the link
    H-->>S: an error
    Note over S: the file is still submitted, and the student sees a note
  end
  S->>SV: submit(file, code, partner)
  SV->>SV: save the files, and a submission for each of the two
  SV-->>St: what was submitted, and which version
```

### AI-assisted grading
```mermaid
%%{init: {"themeVariables": {"fontSize": "13px"}}}%%
sequenceDiagram
  actor L as Lecturer
  participant A as AIGradingService
  participant R as AIGradingRunner
  participant D as ProjectReader, read_document
  participant G as Gemini (SubmissionReviewer, ClassComparer)
  participant SV as AssignmentService
  actor St as Student
  L->>A: save_settings(notes, solution), request()
  A->>R: enqueue(assignment, job)
  R->>A: run(assignment, job, provider)
  loop each new or changed submission (a pair once)
    A->>D: read the file and the saved code
    D-->>A: texts, pictures, and what wasn't read
    A->>A: measure the longest functions, and how much there is of everything
    A->>G: review(submission)
    G-->>A: requirements and where each is met, deductions with quotes, grade, feedback
    A->>A: find each quote in the files (Places), look for text written to the checker
  end
  A->>G: compare the whole class (summaries and unusual sizes, no names)
  G-->>A: a note for each submission
  A->>A: local text comparison, flags for the lecturer
  L->>A: approve(submission) or approve_all()
  A->>SV: grade(submission, AI grade, feedback)
  L->>SV: set_grades_published(assignment, true)
  SV-->>St: grade and feedback, only after publishing
```

### Anonymous chat message
```mermaid
%%{init: {"themeVariables": {"fontSize": "13px"}}}%%
sequenceDiagram
  actor St as Student
  participant C as ChatService
  participant M as SenderMask
  actor X as Another user
  St->>C: send(body, anonymous=true)
  C->>C: save sender_id with is_anonymous
  X->>C: list_messages(viewer)
  C->>M: name_for(viewer, sender)
  M-->>C: "anonymous", or the real name only for an admin
  C-->>X: JSON without the sender's identity
```
