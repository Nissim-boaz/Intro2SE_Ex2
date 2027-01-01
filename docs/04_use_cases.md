# 4. Main use cases

## Actors
Student, lecturer and admin. External systems: Google (sign-in) and Gemini (AI).

```mermaid
%%{init: {"themeVariables": {"fontSize": "13px"}}}%%
flowchart LR
  S([Student]) --- UC1(Check in to attendance)
  S --- UC2(Appeal attendance)
  S --- UC3(Comment in the chat, optionally anonymously)
  S --- UC4(Vote in a poll)
  S --- UC5(Submit homework and appeal the grade)
  S --- UC6(Watch a recording with its summary)
  S --- UC13(See a timetable)
  L([Lecturer]) --- UC7(Open an attendance sample)
  L --- UC8(Attendance report, manual marks, CSV)
  L --- UC9(Create a poll)
  L --- UC10(Upload and publish a recording)
  L --- UC11(Grade homework with AI suggestions)
  L --- UC13
  A([Admin]) --- UC12(Manage users, courses and sign-ups)
  A --- UC13
```

## Client stories
- As a **lecturer**, I want students to mark attendance from their phones in seconds, so that I don't spend lesson time on a roll call.
- As a **lecturer**, I want a spreadsheet of attendance per lesson, so that I can keep records.
- As a **student**, I want to check in with one tap, and to appeal if my phone missed the signal.
- As a **student**, I want to ask or comment during class or after it, anonymously if I choose.
- As a **student**, I want to send a picture or a document in the chat, so that everyone sees what I'm asking about.
- As a **student**, I want one timetable with the hours, the due dates and the exams of all my courses, so that I don't have to collect them from each course.
- As a **student**, I want to see my average, once I have final grades.
- As a **lecturer**, I want a quick poll on what I just taught.
- As a **lecturer**, I want a summary and chapters for my lesson recording.
- As a **lecturer**, I want suggested grades and feedback that I approve, and a warning about copied work.
- As a **lecturer**, I want to see the exact line of code that each deduction is about.
- As a **student**, I want to submit a GitHub link, alone or with my partner, and know which version was submitted.
- As a **lecturer**, I want to choose if an assignment includes code from GitHub, so that an assignment of a document only stays simple.
- As a **lecturer**, I want to see how a project was built, and not only its last version, so that I can ask a pair about work that one of them did alone.
- As an **admin**, I want to import the class list and control who can sign in.

## UC-1 Check in to attendance (main)
- **Actor:** student. **Before:** signed in, enrolled in the course, and a sample is open.
- **Main flow:**
  1. The check-in button appears on the course page.
  2. The student taps it and allows the microphone (only the first time).
  3. The phone listens for up to 10 seconds and decodes the code.
  4. The phone sends the code to the server.
  5. The server checks the code and saves the record. The name appears on the projected screen.
- **Other flows:**
  - Wrong or old code: an error message; the student can try again while the sample is open.
  - 5 wrong codes: the student is locked out of this sample.
  - Already checked in, or the sample is closed: an error message.
  - The phone can't decode the signal: the lecturer marks the student by hand (UC-8), or the student appeals (UC-2).
- **After:** one record for this student in this sample.

### Attendance: the happy case and the edge cases
The happy case is the main flow above: the student is in the room, the phone hears the signal, and the name shows up on the screen within seconds. The edge cases, and what the system does about each:

| Edge case | What happens |
|---|---|
| The student arrives after the sample closed | The lecturer can open another sample later in the lesson (up to 5). The report shows a percentage per student, so arriving late or leaving early shows up as a lower percentage |
| The phone can't hear the signal (far seat, noise, a weak speaker) | The student retries while the sample is open. If it still fails, the lecturer marks the student by hand, or the student appeals afterwards (UC-2). Manual marks are labeled in the report |
| The student denies the microphone permission | Nothing is sent, and the page explains how to allow it. The fallbacks are the same as above |
| The sample closes while the phone is still listening | A valid code that arrives up to 4 seconds after closing still counts (FR-7) |
| A recording of the signal is sent to a friend outside | It arrives too old: a code is valid for at most 8 seconds, and a replayed code is refused |
| A friend in the room checks in for an absent student | They would need to sign in to the absent student's Google account. We assume students don't share accounts |
| Someone guesses codes | After 5 wrong codes the student is locked out of that sample (FR-8) |
| A student streams the sound live to a friend outside (a call) | Not blocked. The code would be fresh. The lecturer sees the live list on the screen and can compare it with the room. This is a known limit |
| The number of names doesn't match the people in the room | The lecturer cancels the record (FR-10). Every check-in is tied to a signed-in account, so the lecturer knows exactly who checked in |

## UC-2 Appeal attendance
- **Actor:** student. **Before:** a sample of the lesson closed without a record for this student.
- **Main flow:** the student opens their attendance, sees the missed sample, writes a short reason and sends the appeal. The lecturer sees it at the top of the lesson report and accepts it (the student is marked present) or rejects it, with an optional reply. The student sees the result.
- **Other flows:** one appeal per sample; no appeal while the sample is still open.

## UC-7 Open an attendance sample
- **Actor:** lecturer.
- **Main flow:** enter a lesson number and open a sample (a new number starts a new lesson); project the sample screen; press start; the chime and the signal play; the list of names updates live; the sample closes when its time is up.
- **Other flow:** the lesson already has 5 samples, so the sample is refused.

## UC-8 Report and manual marks
- **Actor:** lecturer.
- **Main flow:** open the lesson report (students by samples, with a percentage); mark a student present or cancel a record (manual marks are labeled); answer the open appeals at the top (accept marks the student present, and a reply is optional); export the CSV.

## UC-3, UC-4, UC-9 Chat and polls
- The student writes a message, optionally anonymous, replies and reacts. The plus button adds pictures, videos and documents, and opens the camera. A long press on a message, or the arrow in its corner, opens the menu, where the student can also copy it or choose several messages. For the lecturer and the admin it also has the poll.
- The lecturer creates a poll (anonymous or open). Everyone else votes once and can change the vote, and the results update live.
- **Other flows:** too many files at once, so only the first ones are added and a short message says so; a file that is too large or of a type that isn't allowed is refused, and the text that was written stays; no permission for the camera, so the window says how to allow it.

## UC-5 Submit homework and appeal the grade
- **Actor:** student. **Before:** the assignment is published.
- **Main flow:** the student uploads a file. If the lecturer allowed code from GitHub, the student can also give a link to a project, with a file or without one, and if the file has a link to GitHub in it, the site finds it. The code is saved as it is at that moment. In an assignment for pairs the student also chooses a partner, and the submission shows for both. Until grades are published they can replace it. After the lecturer publishes, the student sees the grade and the feedback, and can appeal once with a reason. When all the grades of a course are published, it gets a final grade and starts to count in the general average on the home page.
- **Other flows:** a submission after the due date is accepted and marked late; once the solution is published, submission closes; a typed link that doesn't open is refused, and what was typed stays in the form; a link inside a file that doesn't open (a private project, for example) doesn't lose the file, and the student sees a note; the chosen partner already submitted something else, so the two are a pair only when both chose each other.

## UC-6 Watch a recording
- **Actor:** student. **Before:** the lecturer published the recording.
- **Main flow:** the student opens the recording and gets a player with chapters, the summary, the key points and the transcript. Tapping a chapter jumps to its time.

## UC-10 Recording
- The lecturer uploads a file and sees how much was sent. If the connection drops, the upload continues by itself; if the page was closed, choosing the same file again continues it. Its status moves through uploaded, transcribing, summarizing and ready (or failed, with a retry).
- The lecturer edits the draft and publishes it. Students watch it with chapters, the summary and the transcript.
- **Other flows:** the good AI models are busy, so the server waits for them for a few minutes. If only the backup model answers, the lecturer sees a note and can ask for a new summary.

## UC-11 Grade homework with AI
- The lecturer can add grading notes and a reference solution, then starts the AI check.
- For each submission the lecturer sees a suggested grade, a reason, feedback with deductions, a class note and a copy warning. Each deduction is a link to the line in the submitted code, with the note next to it. They approve one or all.
- For code from GitHub the lecturer also sees how the project was built: the commits and the added lines by day and by person, the issues and the pull requests. It is information and not a grade, unless the lecturer wrote in the notes how many points the way of working is worth.
- The lecturer publishes the grades to everyone at once. A student can appeal once.
- **Other flows:** Gemini is busy, so the server waits for a good model for a while and then uses the simplest one, and the lecturer can have those submissions checked again; a submission whose review failed is picked up by the next run; a project is too big for one request, so the AI reads its main files, and the lecturer sees which files it didn't read; a submission asks the checker for a good grade, so the lecturer gets an alert; the reference solution can't be read, so the check goes on without it and says so; GitHub didn't answer when the project was submitted, so the lecturer reads the commits and the issues later with a button, and until then no points are taken off for them.

## UC-12 Manage users, courses and sign-ups
- **Actor:** admin.
- **Main flow:** the admin imports the class list from CSV or XLSX (a Moodle participants export works as is), creates a course and enrolls the lecturer and the students. People who aren't listed send a sign-up request, and the admin approves it (choosing the role) or rejects it.
- **Other flows:** rows without a valid email are skipped and listed by row number, and people who are already listed aren't added twice; nobody can ask to be an admin; the last admin can't be removed.

## UC-13 Timetable
- **Actors:** student, lecturer and admin.
- **Main flow:** the lecturer asks for the fixed hours of the course: the kind, the day, the hours and the place. An admin sees the request and approves it. From then on everyone in the course sees the hours in their calendar, with the due dates and the exams, and can move between days, weeks, months and years.
- **Other flows:** a student adds an event of their own, like work, and later drags it to another hour, and only they see it; a student looks for an event by its name; a course has a few tutorial groups, so each student hides the ones that aren't theirs; the admin corrects a request before approving it, or refuses it with an answer that the lecturer sees; an admin writes the hours directly; an hour or a due date changes, and it changes for everyone at once; a user connects the timetable to Google Calendar or to the iPhone, or imports events from there; two things are at the same time, so they show side by side.
