"""Lesson recordings: upload, then transcription and summary in the background."""
from __future__ import annotations

import json
import logging
import queue
import sqlite3
import threading
import time
from dataclasses import dataclass

from ..errors import NotFound, ValidationError
from .content import FileStore
from .llm import CourseTermsWriter, LessonFeedbackWriter, LessonSummarizer, LLMError
from .long_transcription import AudioSplitter, Chunk, ChunkedTranscription
from .transcription import DEFAULT_TERMS, LessonHint, Segment, Transcriber, build_transcriber

log = logging.getLogger(__name__)

MEDIA_EXTENSIONS = (".mp4", ".mov", ".m4v", ".webm", ".mkv", ".mp3", ".m4a", ".wav", ".ogg", ".aac", ".flac")
STATUS_LABELS = {
    "uploaded": "ממתין לתמלול",
    "transcribing": "בתמלול",
    "summarizing": "מסכם",
    "ready": "מוכן",
    "failed": "נכשל",
}


@dataclass
class Recording:
    """A lesson recording with its transcript, summary, chapters and the lecturer's private feedback."""

    id: int
    course_id: int
    title: str
    file_path: str
    mime: str
    status: str
    transcript: list[dict]
    summary: str
    key_points: list[str]
    chapters: list[dict]
    error: str
    created_at: str
    published: bool = False
    feedback_status: str = ""          # '' | pending | ready | failed
    feedback: dict | None = None       # {overall, strengths, items}, only for the course's lecturer
    feedback_error: str = ""
    feedback_job: int = 0
    feedback_at: float = 0.0
    transcript_edited_at: float = 0.0
    uploaded_by: int | None = None     # who uploaded it. Only they get the personal feedback
    summary_weak: bool = False         # the backup model wrote the summary, so the lecturer may ask for a new one

    @property
    def can_request_feedback(self) -> bool:
        """One feedback per recording. New feedback is allowed only if the lecturer edited the transcript after it was written,
        or if the backup model wrote it."""
        if self.processing or not self.transcript or self.feedback_status == "pending":
            return False
        if self.feedback_status == "ready":
            return self.transcript_edited_at > self.feedback_at or bool((self.feedback or {}).get("weak"))
        return True  # not written yet, failed, or cancelled

    @property
    def status_label(self) -> str:
        return STATUS_LABELS[self.status]

    @property
    def processing(self) -> bool:
        """Still being transcribed or summarized."""
        return self.status in ("uploaded", "transcribing", "summarizing")

    @property
    def editable(self) -> bool:
        """Editing is allowed only after processing ends, so the automatic summary doesn't overwrite the lecturer's fixes."""
        return not self.processing

    @property
    def is_video(self) -> bool:
        return self.mime.startswith("video/")

    @classmethod
    def from_row(cls, r) -> "Recording":
        return cls(
            r["id"], r["course_id"], r["title"], r["file_path"], r["mime"], r["status"],
            json.loads(r["transcript_json"]), r["summary"], json.loads(r["key_points_json"]),
            json.loads(r["chapters_json"]), r["error"], r["created_at"], bool(r["published"]),
            r["feedback_status"], json.loads(r["feedback_json"]) if r["feedback_json"] else None, r["feedback_error"],
            r["feedback_job"], r["feedback_at"], r["transcript_edited_at"], r["uploaded_by"], bool(r["summary_weak"]),
        )


def parse_clock(value: str) -> int:
    """'75', '1:15' or '1:02:30' -> seconds."""
    value = (value or "").strip()
    parts = value.split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        raise ValidationError(f"הזמן ״{value}״ לא תקין. כתוב אותו כמו 1:15")
    if not 1 <= len(nums) <= 3 or any(n < 0 for n in nums) or any(n > 59 for n in nums[1:]):
        raise ValidationError(f"הזמן ״{value}״ לא תקין. כתוב אותו כמו 1:15")
    seconds = 0
    for n in nums:
        seconds = seconds * 60 + n
    return seconds


class RecordingService:
    """Recordings: upload, visibility, the lecturer's edits, and the background processing steps."""

    def __init__(self, db: sqlite3.Connection, files: FileStore):
        self.db = db
        self.files = files

    def create(self, course_id: int, title: str, filename: str, mime: str, upload,
               uploaded_by: int | None = None) -> Recording:
        """Save the uploaded file and create the recording as a draft."""
        self.check_filename(filename)
        rel = self.files.save_stream(f"recordings/{course_id}", filename, upload)
        return self.add_stored(course_id, title, filename, mime, rel, uploaded_by)

    @staticmethod
    def check_filename(filename: str) -> None:
        """Refuse anything that isn't audio or video, by the file's extension."""
        if not filename:
            raise ValidationError("בחר קובץ וידאו או אודיו")
        if not filename.lower().endswith(MEDIA_EXTENSIONS):
            raise ValidationError("אפשר להעלות קובץ וידאו או אודיו (למשל mp4 או mp3)")

    def add_stored(self, course_id: int, title: str, filename: str, mime: str, rel: str,
                   uploaded_by: int | None = None) -> Recording:
        """Create a draft recording for a file that is already in the store.
        Guesses the mime type if the browser didn't send one."""
        if not mime.startswith(("video/", "audio/")):
            mime = "video/mp4" if filename.lower().endswith((".mp4", ".mov", ".m4v", ".webm", ".mkv")) else "audio/mpeg"
        cur = self.db.execute(  # published=0: starts as a draft only the lecturer sees
            "INSERT INTO recordings (course_id, title, file_path, mime, published, uploaded_by) VALUES (?, ?, ?, ?, 0, ?)",
            (course_id, title.strip() or filename, rel, mime, uploaded_by),
        )
        self.db.commit()
        return self.get(cur.lastrowid)

    @staticmethod
    def feedback_owner_ok(rec: Recording, user, enrollments) -> bool:
        """The personal feedback is a review of whoever taught the lesson, so only the lecturer who uploaded the recording sees it.
        When the uploader is no longer a lecturer in the course (an admin uploaded it, they were removed from the course,
        or an old recording with no uploader), the feedback is open to all the course's lecturers, so it isn't left orphaned.
        An admin never sees it.
        """
        if enrollments.role_in(rec.course_id, user) != "lecturer":
            return False
        if rec.uploaded_by == user.id:
            return True
        uploader = enrollments.db.execute(
            "SELECT role FROM enrollments WHERE course_id = ? AND user_id = ?", (rec.course_id, rec.uploaded_by)
        ).fetchone()
        return uploader is None or uploader["role"] != "lecturer"

    def get(self, recording_id: int) -> Recording:
        """The recording, or NotFound."""
        row = self.db.execute("SELECT * FROM recordings WHERE id = ?", (recording_id,)).fetchone()
        if row is None:
            raise NotFound("ההקלטה לא נמצאה")
        return Recording.from_row(row)

    def list(self, course_id: int, include_drafts: bool = True) -> list[Recording]:
        """The course's recordings, newest first, without their transcripts (for four hours that is a lot of text
        to read for a card). Students get include_drafts=False and see only published ones."""
        columns = [r["name"] for r in self.db.execute("PRAGMA table_info(recordings)") if r["name"] != "transcript_json"]
        sql = f"SELECT {', '.join(columns)}, '[]' AS transcript_json FROM recordings WHERE course_id = ?"
        if not include_drafts:
            sql += " AND published = 1"
        rows = self.db.execute(sql + " ORDER BY id DESC", (course_id,))
        return [Recording.from_row(r) for r in rows]

    def get_visible(self, recording_id: int, can_manage: bool) -> Recording:
        """A draft looks as if it doesn't exist to someone who doesn't manage the course."""
        rec = self.get(recording_id)
        if not rec.published and not can_manage:
            raise NotFound("ההקלטה לא נמצאה")
        return rec

    # ---------- publishing and editing (lecturer) ----------
    def set_published(self, recording_id: int, published: bool) -> None:
        """Publish to students, or turn back into a draft."""
        self.get(recording_id)
        self._set(recording_id, published=1 if published else 0)

    def update_details(self, recording_id: int, title: str, summary: str,
                       key_points: list[str], chapters: list[tuple[str, str]]) -> Recording:
        """Save the title, summary, key points and chapters.
        chapters: pairs of (time as text, title). A time is written like 1:05 or 1:02:30.
        """
        rec = self.get(recording_id)
        if not rec.editable:
            raise ValidationError("אפשר לערוך אחרי שהתמלול והסיכום מסתיימים")
        title = (title or "").strip()
        if not title:
            raise ValidationError("צריך לתת להקלטה שם")
        cleaned_chapters = self._clean_chapters(chapters)
        self._set(
            recording_id,
            title=title,
            summary=(summary or "").strip(),
            key_points_json=json.dumps([p.strip() for p in key_points if p and p.strip()], ensure_ascii=False),
            chapters_json=json.dumps(cleaned_chapters, ensure_ascii=False),
            summary_weak=0,  # the lecturer went over it
        )
        return self.get(recording_id)

    @staticmethod
    def _clean_chapters(chapters: list[tuple[str, str]]) -> list[dict]:
        """The lecturer's chapters as [{start, title}] sorted by time. Empty rows are skipped;
        a chapter without a title, a bad time, or two chapters at the same time are refused."""
        cleaned = []
        for raw_time, raw_title in chapters:
            raw_time, raw_title = (raw_time or "").strip(), (raw_title or "").strip()
            if not raw_time and not raw_title:
                continue  # an empty row left in the form
            if not raw_title:
                raise ValidationError(f"לפרק שמתחיל ב-{raw_time} חסרה כותרת")
            cleaned.append({"start": parse_clock(raw_time), "title": raw_title})
        cleaned.sort(key=lambda c: c["start"])
        starts = [c["start"] for c in cleaned]
        if len(set(starts)) != len(starts):
            raise ValidationError("יש שני פרקים שמתחילים באותו זמן")
        return cleaned

    # ---------- private feedback for the lecturer ----------
    def request_feedback(self, recording_id: int) -> int:
        """Mark that the lecturer asked for feedback and return a job number. The writing itself runs in the background (write_feedback)."""
        rec = self.get(recording_id)
        if rec.processing or not rec.transcript:
            raise ValidationError("אפשר לבקש משוב אחרי שהתמלול מסתיים")
        if rec.feedback_status == "pending":
            return rec.feedback_job  # a double click: don't open a second request
        if not rec.can_request_feedback:
            raise ValidationError("כבר יש משוב להקלטה הזו. אחרי שתערוך ותשמור את התמלול אפשר לכתוב משוב חדש")
        job = rec.feedback_job + 1
        self._set(recording_id, feedback_status="pending", feedback_error="", feedback_job=job)
        return job

    def cancel_feedback(self, recording_id: int) -> None:
        """Cancel while writing. If there was earlier feedback, go back to it. The cancelled job's result will be thrown away."""
        rec = self.get(recording_id)
        if rec.feedback_status != "pending":
            return
        previous = "ready" if rec.feedback else ""
        self._set(recording_id, feedback_status=previous, feedback_job=rec.feedback_job + 1)

    def pending_feedback_ids(self) -> list[tuple[int, int]]:
        """(recording id, job number) of every feedback still waiting to be written."""
        rows = self.db.execute("SELECT id, feedback_job FROM recordings WHERE feedback_status = 'pending' ORDER BY id")
        return [(r["id"], r["feedback_job"]) for r in rows]

    def write_feedback(self, recording_id: int, writer, job: int | None = None) -> Recording:
        """Write the feedback (in the background thread) and save it.
        job: the request number. If the lecturer cancelled (or asked again) in the meantime, this result is no longer
        relevant and is thrown away.
        """
        rec = self.get(recording_id)
        job = rec.feedback_job if job is None else job
        try:
            fb = writer.write([Segment(**s) for s in rec.transcript], course=self._course(rec)["name"])
            fields = dict(
                feedback_status="ready",
                feedback_json=json.dumps(
                    {"overall": fb.overall, "strengths": fb.strengths, "items": fb.items, "weak": fb.weak}, ensure_ascii=False
                ),
                feedback_error="",
                feedback_at=time.time(),
            )
        except Exception as err:  # LLMError, network: don't leave the feedback stuck on "writing"
            log.exception("feedback for recording %s failed", recording_id)
            fields = dict(feedback_status="failed", feedback_error=str(err)[:500])
        current = self.get(recording_id)
        if current.feedback_status == "pending" and current.feedback_job == job:
            self._set(recording_id, **fields)
        return self.get(recording_id)

    def update_transcript(self, recording_id: int, texts: list[str]) -> Recording:
        """Replace only the text of each segment. The times stay as the transcription set them, so jumping in the player keeps working."""
        rec = self.get(recording_id)
        if not rec.editable:
            raise ValidationError("אפשר לערוך אחרי שהתמלול והסיכום מסתיימים")
        if len(texts) != len(rec.transcript):
            raise ValidationError("התמלול השתנה בזמן העריכה. רענן את העמוד ונסה שוב")
        segments = [dict(seg, text=(text or "").strip()) for seg, text in zip(rec.transcript, texts)]
        if segments == rec.transcript:
            return rec  # saving without a change to the transcript doesn't allow new feedback
        self._set(recording_id, transcript_json=json.dumps(segments, ensure_ascii=False),
                  transcript_edited_at=time.time())
        return self.get(recording_id)

    def pending_ids(self) -> list[int]:
        """Recordings that still need processing."""
        rows = self.db.execute(
            "SELECT id FROM recordings WHERE status IN ('uploaded', 'transcribing', 'summarizing') ORDER BY id"
        )
        return [r["id"] for r in rows]

    def delete(self, recording_id: int) -> None:
        """Delete the recording and its file."""
        rec = self.get(recording_id)
        self.db.execute("DELETE FROM recordings WHERE id = ?", (recording_id,))
        self.db.commit()
        self.files.delete(rec.file_path)

    def retry(self, recording_id: int) -> None:
        """Queue a failed recording again."""
        rec = self.get(recording_id)
        if rec.status != "failed":
            raise ValidationError("אפשר לנסות שוב רק הקלטה שנכשלה")
        self._set(recording_id, status="uploaded", error="")

    def rewrite_summary(self, recording_id: int) -> None:
        """Queue a new summary in place of one that the backup model wrote. The transcript is there, so only the summary runs."""
        rec = self.get(recording_id)
        if rec.processing or not rec.summary_weak:
            raise ValidationError("אפשר לכתוב מחדש רק סיכום שנכתב במודל הגיבוי")
        self._set(recording_id, status="summarizing")

    def progress(self, recording_id: int) -> int | None:
        """How much of the transcription is done, in percent. None when it isn't being transcribed in parts right now."""
        row = self.db.execute(
            "SELECT status, parts_total, (SELECT COUNT(*) FROM recording_parts WHERE recording_id = r.id) AS done "
            "FROM recordings r WHERE id = ?", (recording_id,)).fetchone()
        if row is None or row["status"] != "transcribing" or not row["parts_total"]:
            return None
        return min(100, 100 * row["done"] // row["parts_total"])

    def _set(self, recording_id: int, **fields) -> None:
        """Update some columns of a recording and commit."""
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.db.execute(f"UPDATE recordings SET {cols} WHERE id = ?", (*fields.values(), recording_id))
        self.db.commit()

    def _course(self, rec: Recording) -> sqlite3.Row:
        """The name and description of the recording's course: context for the transcription and for the AI."""
        return self.db.execute("SELECT name, description FROM courses WHERE id = ?", (rec.course_id,)).fetchone()

    def process(self, recording_id: int, transcriber: Transcriber, summarizer: LessonSummarizer,
                splitter: AudioSplitter | None = None, terms_writer: CourseTermsWriter | None = None) -> Recording:
        """Transcribe (if there is no transcript yet), then summarize. Any error marks the recording as failed.
        The transcript is saved even if the summary fails, so a retry summarizes without transcribing again.
        With a splitter the recording is transcribed in parts, and a retry continues from the parts that are done.
        With a terms_writer the transcriber also gets the professional terms of this course.
        """
        rec = self.get(recording_id)
        segments = [Segment(**s) for s in rec.transcript]
        try:
            if not segments:
                segments = self._transcribe(rec, transcriber, splitter, terms_writer)
            self._set(recording_id, status="summarizing")
            result = summarizer.summarize(segments, course=self._course(rec)["name"])
            self._set(
                recording_id,
                status="ready",
                summary=result.summary,
                key_points_json=json.dumps(result.key_points, ensure_ascii=False),
                chapters_json=json.dumps(result.chapters, ensure_ascii=False),
                summary_weak=int(result.weak),
                error="",
            )
        except (LLMError, RuntimeError, OSError) as err:
            log.exception("recording %s failed", recording_id)
            self._set(recording_id, status="failed", error=str(err)[:500])
        except Exception as err:  # don't leave a recording stuck on "transcribing"
            log.exception("recording %s failed", recording_id)
            self._set(recording_id, status="failed", error=f"שגיאה לא צפויה: {err}"[:500])
        return self.get(recording_id)

    def _hint(self, rec: Recording, terms_writer: CourseTermsWriter | None) -> LessonHint:
        """The course's name and terms for the transcriber. If the AI can't list the terms, the default ones are enough."""
        course = self._course(rec)
        terms: list[str] = []
        if terms_writer:
            try:
                terms = terms_writer.write(course["name"], course["description"])
            except LLMError as err:
                log.warning("no terms for course %s: %s", rec.course_id, err)
        return LessonHint(course["name"], tuple(dict.fromkeys([*terms, *DEFAULT_TERMS])))

    def _transcribe(self, rec: Recording, transcriber: Transcriber, splitter: AudioSplitter | None,
                    terms_writer: CourseTermsWriter | None) -> list[Segment]:
        """Transcribe the file with the course's name and terms as a hint, and save the transcript."""
        self._set(rec.id, status="transcribing")
        hint = self._hint(rec, terms_writer)
        media = str(self.files.path(rec.file_path))
        if splitter is None:
            segments = transcriber.transcribe(media, hint=hint)
        else:
            segments = ChunkedTranscription(transcriber, splitter).run(
                media, hint, self._saved_parts(rec.id),
                on_plan=lambda total: self._set(rec.id, parts_total=total),
                on_part=lambda chunk, part: self._save_part(rec.id, chunk, part),
            )
        self._set(rec.id, transcript_json=self._dump(segments))
        self.db.execute("DELETE FROM recording_parts WHERE recording_id = ?", (rec.id,))
        self.db.commit()
        return segments

    @staticmethod
    def _dump(segments: list[Segment]) -> str:
        return json.dumps([{"start": s.start, "end": s.end, "text": s.text} for s in segments], ensure_ascii=False)

    def _saved_parts(self, recording_id: int) -> dict[int, tuple[float, list[Segment]]]:
        """The parts already transcribed in an earlier try that didn't finish: {index: (start, segments)}."""
        rows = self.db.execute("SELECT * FROM recording_parts WHERE recording_id = ?", (recording_id,))
        return {r["idx"]: (r["start"], [Segment(**s) for s in json.loads(r["segments_json"])]) for r in rows}

    def _save_part(self, recording_id: int, chunk: Chunk, segments: list[Segment]) -> None:
        """Save one finished part. If the recording was deleted in the meantime, NotFound stops the transcription."""
        self.get(recording_id)
        self.db.execute(
            "INSERT OR REPLACE INTO recording_parts (recording_id, idx, start, segments_json) VALUES (?, ?, ?, ?)",
            (recording_id, chunk.index, chunk.start, self._dump(segments)))
        self.db.commit()


class BackgroundJobRunner:
    """Two threads, each with its own queue: one transcribes and summarizes, the other writes the lecturer's feedback.
    The feedback may wait a few minutes for a good model, and a new recording shouldn't wait behind it.
    If Whisper is needed, its model is loaded once and stays in memory.
    """

    # People study from the summary and learn from the feedback, so these wait for a good model.
    # The list of terms only helps the transcription, and the fastest model writes it well enough.
    PATIENT = {"timeout_seconds": 150, "patience_seconds": 480}
    QUICK = {"timeout_seconds": 20, "attempts": 1, "prefer_fast": True}

    def __init__(self, db_path: str, files: FileStore, transcriber: Transcriber, provider_factory):
        self.db_path = db_path
        self.files = files
        self.transcriber = transcriber
        self.provider_factory = provider_factory  # called again for each job, with PATIENT or QUICK
        self.recordings: "queue.Queue[tuple]" = queue.Queue()  # (recording id,)
        self.feedback: "queue.Queue[tuple]" = queue.Queue()    # (recording id, job number)

    def start(self) -> None:
        """Queue what was left from the previous run, then start the threads."""
        from ..db import connect

        conn = connect(self.db_path)
        try:  # what was left from the previous run
            service = RecordingService(conn, self.files)
            for rid in service.pending_ids():
                self.enqueue(rid)
            for rid, job in service.pending_feedback_ids():
                self.enqueue_feedback(rid, job)
        finally:
            conn.close()
        threading.Thread(target=self._run, args=(self.recordings, self._process), name="recordings", daemon=True).start()
        threading.Thread(target=self._run, args=(self.feedback, self._write_feedback), name="feedback", daemon=True).start()

    def enqueue(self, recording_id: int) -> None:
        """Queue a recording for transcription and summary."""
        self.recordings.put((recording_id,))

    def enqueue_feedback(self, recording_id: int, job: int) -> None:
        """Queue the writing of feedback."""
        self.feedback.put((recording_id, job))

    def _run(self, jobs: queue.Queue, work) -> None:
        """A thread's loop: take the next job and run it with its own DB connection."""
        from ..db import connect

        while True:
            job = jobs.get()
            conn = connect(self.db_path)
            try:
                work(RecordingService(conn, self.files), *job)
            except NotFound:
                pass  # the recording was deleted in the meantime
            except Exception:  # one bad job must not stop the ones after it
                log.exception("a recording job failed: %s", job)
            finally:
                conn.close()

    def _process(self, service: RecordingService, recording_id: int) -> None:
        service.process(recording_id, self.transcriber, LessonSummarizer(self._provider(self.PATIENT)),
                        AudioSplitter(), CourseTermsWriter(self._provider(self.QUICK)))

    def _write_feedback(self, service: RecordingService, recording_id: int, job: int) -> None:
        service.write_feedback(recording_id, LessonFeedbackWriter(self._provider(self.PATIENT)), job)

    def _provider(self, options: dict):
        """The model layer for one job. Without a key, a provider that explains what is missing."""
        try:
            return self.provider_factory(**options)
        except LLMError as err:
            return _FailingProvider(str(err))


class _FailingProvider:
    """When there is no GEMINI_API_KEY: every try returns the same clear message."""

    weak = False

    def __init__(self, message: str):
        self.message = message

    def generate_json(self, prompt):
        raise LLMError(self.message)


def start_runner(app) -> None:
    """Called from create_app. Under the debug reloader, only the inner process runs the thread."""
    import os

    debug = app.debug or os.environ.get("FLASK_DEBUG") == "1"
    if debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return
    from .llm import GeminiProvider

    cfg = app.config
    runner = BackgroundJobRunner(
        cfg["DATABASE"],
        FileStore(cfg["UPLOAD_DIR"]),
        build_transcriber(cfg),
        lambda **options: GeminiProvider(cfg["GEMINI_API_KEY"], cfg["GEMINI_MODEL"], cfg["GEMINI_FALLBACK_MODELS"], **options),
    )
    runner.start()
    app.extensions["recording_runner"] = runner
