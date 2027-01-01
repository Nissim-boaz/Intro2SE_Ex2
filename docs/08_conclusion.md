# 8. Conclusion

## What we built
Moodle+ is a course website in Hebrew, designed for phones first. The main feature is attendance: the classroom computer plays a code that most people can't hear and that changes every few seconds. The students' phones decode it and check in, and the lecturer sees a live list and exports a CSV. Around it there are a course chat with anonymous messages, polls, recordings with a transcript and an AI summary, and homework grading with AI suggestions and a copy check. Homework can be a file, a whole project or a link to GitHub, from one student or from a pair, and every deduction that the AI suggests leads to the line it is about. Each user also has a calendar, which is built from the hours, the due dates and the exams of their courses, and works like the calendar of a phone.

## Results
- All five features in the brief work in the app, plus admin screens, sign-up requests, a gradebook with weights and a general average, a calendar, and appeals.
- 686 automated tests pass. They use a fake clock and fakes for transcription, the AI and Google, so they need no network.
- Real runs worked: attendance by sound in an auditorium, both with the computer's own speaker and with an external speaker; Google sign-in, a permanent HTTPS address through Tailscale Funnel, a lesson recording through ffmpeg, Whisper and Gemini, and an AI review of a real submission.

## What worked well
- The 4-second HMAC code, valid for at most 8 seconds, makes forwarding a recording of the signal useless. Only a number leaves the phone.
- Thin routes with all the logic in services made the rules easy to test.
- Manual marks and appeals cover the cases where a phone misses the sound.

## Limits and lessons
- Decoding depends on the speakers, the distance and the noise, so we added the `/debug/audio` page and the manual fallback.
- AI output can be wrong, so it stays a suggestion until the lecturer approves it. On a real project that a person had also graded, the first versions were much more generous than the person. What helped most was asking for a list of all the requirements, with where each one was found, and the lecturer sees this list too.
- The AI reads code and doesn't run it, because running students' code on the server isn't safe. So a bug that shows only when the program runs is left for the lecturer to find.
- The commits of a project tell part of the story only. The names and the times in them are written by the student's computer and can be changed, and two students may work on one computer. The number of lines doesn't tell how hard they were to write. So the site shows them to the lecturer and doesn't turn them into a number.
- The Gemini free tier can be overloaded (we saw 503 errors), so the client moves between several models. The small model that always answers makes mistakes, so a summary waits for a better one, and a summary it did write is marked.
- On the free tier Google may use the content, so recordings with sensitive information shouldn't be uploaded.
- We chose polling (every 2.5 seconds in the chat) over sockets, to keep it simple.

## Future work
Sockets instead of polling, hosting on a server with backups, an option for a local AI model, and more languages.
