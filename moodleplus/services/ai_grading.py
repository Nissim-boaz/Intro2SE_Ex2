"""Grading assignments with AI.

The AI only suggests: a grade, a reason for the lecturer and constructive feedback for the student. Nothing reaches
the student until the lecturer approves and publishes. After all submissions are reviewed, one pass over the whole
class adds a note to each student relative to the class (no names), and a local text-similarity check flags
submissions that look copied, for the lecturer only. Work of a pair is reviewed once, and both partners get the result.

What the AI is asked, and what is done with its answer, is in ai_review.py. This file runs it for a whole class.
"""
from __future__ import annotations

import logging
import queue
import sqlite3
import threading
import time
from typing import Callable

from ..errors import NotFound, ValidationError
from .ai_review import ClassComparer, SubmissionReviewer, Work
from .assignments import Assignment, AssignmentService, WhatWasRead, saved_as
from .code_measures import sizes, unusual
from .content import FileStore
from .documents import MAX_BLOBS, MAX_TOKENS, Document, read_document, shingles, similarity, together
from .llm import LLMError, LLMProvider

log = logging.getLogger(__name__)

SIMILAR_AT = 0.5            # half of the 5-word runs in common: almost surely not by chance
MIN_SHINGLES = 60           # a submission that is too short isn't checked for similarity
# the assignment's own file and the sample solution can take up to a quarter of the request each. The rest is for the submission
GIVEN_TOKENS, GIVEN_BLOBS = MAX_TOKENS // 4, MAX_BLOBS // 4
ALERT = "בהגשה כתוב משהו שפונה לבודק. הציון המוצע לא מתחשב בזה: "


# ---------- the service ----------
class AIGradingService:
    """The lecturer's AI tools: settings, starting and cancelling a check, the check itself, and approving suggestions."""

    def __init__(self, db: sqlite3.Connection, files: FileStore, clock: Callable[[], float] = time.time):
        self.db = db
        self.files = files
        self.clock = clock
        self.assignments = AssignmentService(db, files, clock)

    # ----- lecturer settings -----
    def save_settings(self, assignment_id: int, guidelines: str, file_name: str = "", upload=None,
                      remove_solution: bool = False) -> Assignment:
        """Save the focus points, and replace or remove the sample solution."""
        a = self.assignments.get(assignment_id)
        path, name = a.ai_solution_path, a.ai_solution_name
        if file_name or remove_solution:
            self.files.delete(path)
            path, name = "", ""
        if file_name:
            path, name = self.files.save_stream(f"assignments/{a.course_id}/solutions", file_name, upload), file_name
        self.db.execute("UPDATE assignments SET ai_guidelines = ?, ai_solution_path = ?, ai_solution_name = ? "
                        "WHERE id = ?", ((guidelines or "").strip()[:8000], path, name, assignment_id))
        self.db.commit()
        return self.assignments.get(assignment_id)

    # ----- running -----
    def to_review(self, assignment_id: int) -> list[int]:
        """Submissions of the course's students not yet reviewed by the AI, resubmitted after the review,
        or whose review failed (Gemini busy, for example), so running the check again picks them up.
        Work of a pair is here once."""
        rows = self.db.execute(
            "SELECT s.id, s.student_id, s.partner_id FROM submissions s JOIN assignments a ON a.id = s.assignment_id "
            "JOIN enrollments e ON e.user_id = s.student_id AND e.course_id = a.course_id AND e.role = 'student' "
            "WHERE s.assignment_id = ? AND (s.ai_at < s.submitted_at "
            "OR (s.ai_grade IS NULL AND s.ai_error != '')) ORDER BY s.id",
            (assignment_id,))
        return [work[0]["id"] for work in self._works(rows)]

    @staticmethod
    def _works(rows) -> list[list[sqlite3.Row]]:
        """The rows of submissions by work: one row for a student who submitted alone, two for a pair."""
        works: dict[tuple, list] = {}
        for r in rows:
            student, partner = r["student_id"], r["partner_id"]
            key = (partner, student) if (partner, student) in works else (student, partner)
            works.setdefault(key, []).append(r)
        return list(works.values())

    def request(self, assignment_id: int, redo: bool = False, weak_only: bool = False) -> int:
        """Start a check in the background. Returns a job number: the result of a cancelled or replaced request is thrown away.
        redo=True reviews again the submissions already reviewed, and weak_only=True only the ones that the simplest
        model reviewed. Until there is a new suggestion the earlier one stays: the time of its review is kept as a
        negative number, which means that another review is needed.
        """
        a = self.assignments.get(assignment_id)
        if a.ai_status == "running":
            return a.ai_job
        if redo or weak_only:
            self.db.execute("UPDATE submissions SET ai_at = -abs(ai_at) WHERE assignment_id = ?"
                            + (" AND ai_weak = 1" if weak_only else ""), (assignment_id,))
        total = len(self.to_review(assignment_id))
        if not total:
            raise ValidationError("אין הגשות חדשות לבדיקה")
        self.db.execute("UPDATE assignments SET ai_status = 'running', ai_error = '', ai_job = ai_job + 1, "
                        "ai_done = 0, ai_total = ? WHERE id = ?", (total, assignment_id))
        self.db.commit()
        return self.assignments.get(assignment_id).ai_job

    def cancel(self, assignment_id: int) -> None:
        """Stop a running check. The new job number makes the running thread stop at the next submission."""
        self.db.execute("UPDATE assignments SET ai_status = 'cancelled', ai_job = ai_job + 1 WHERE id = ? "
                        "AND ai_status = 'running'", (assignment_id,))
        self.db.execute("UPDATE submissions SET ai_at = abs(ai_at) WHERE assignment_id = ?", (assignment_id,))
        self.db.commit()

    def pending_jobs(self) -> list[tuple[int, int]]:
        """(assignment id, job number) of every check still running, to resume after a restart."""
        return [(r[0], r[1]) for r in self.db.execute("SELECT id, ai_job FROM assignments WHERE ai_status = 'running'")]

    def _current(self, assignment_id: int, job: int) -> bool:
        """Is this job still the running one? (False after a cancel or a new request.)"""
        row = self.db.execute("SELECT ai_status, ai_job FROM assignments WHERE id = ?", (assignment_id,)).fetchone()
        return bool(row) and row[0] == "running" and row[1] == job

    def run(self, assignment_id: int, job: int, provider: LLMProvider, delay: float = 0.0) -> None:
        """The job itself (in the background thread).

            for each submission still to review:
                stop if the job was cancelled or replaced
                review it and save the suggestion (or the error)
                count it as done, and wait `delay` (the free tier limits requests per minute)
            compare each submission to the class, flag similar submissions
            set the status: done, or failed if not even one submission was reviewed
        """
        try:
            a = self.assignments.get(assignment_id)
        except NotFound:
            return
        questions, problem = self._given("קובץ המטלה", a.file_path, a.file_name)
        solution, another = self._given("הפתרון לדוגמה", a.ai_solution_path, a.ai_solution_name)
        reviewer = SubmissionReviewer(provider)
        failures = 0
        for sid in self.to_review(assignment_id):
            if not self._current(assignment_id, job):
                return  # cancelled, or a new check started
            if not self._review_one(a, reviewer, sid, questions, solution):
                failures += 1
            self.db.execute("UPDATE assignments SET ai_done = ai_done + 1 WHERE id = ? AND ai_job = ?",
                            (assignment_id, job))
            self.db.commit()
            if delay:
                time.sleep(delay)
        if not self._current(assignment_id, job):
            return
        self._compare_class(a, provider)
        self._flag_submissions(assignment_id)
        self._finish(assignment_id, job, failures, [p for p in (problem, another) if p])

    def _given(self, title: str, path: str, name: str) -> tuple[Document | None, str]:
        """A file that the lecturer gave: the questions, or the sample solution. None if there isn't one, or if it can't be
        read. Then, or when it is too long, there are also words to tell the lecturer."""
        if not path:
            return None, ""
        doc = read_document(self.files.path(path), name, GIVEN_BLOBS, GIVEN_TOKENS)
        if not doc.readable or any(b.mime == "application/pdf" and not b.pages for b in doc.blobs):
            return None, f"{title} לא נקרא: {doc.error or 'הקובץ פגום'}"  # sent anyway, it could fail every request
        return doc, f"ה-AI לא קרא את כל {title}" if doc.missed else ""

    def _read(self, file_path: str, file_name: str, code_path: str, given: tuple[Document, ...] = ()) -> Document:
        """All that was submitted, the file and the code from GitHub, as much as fits in one request with the given files."""
        room = MAX_BLOBS - sum(len(b.data) for doc in given for b in doc.blobs)
        budget = MAX_TOKENS - sum(doc.tokens for doc in given)
        file = read_document(self.files.path(file_path), file_name, room, budget) if file_path else None
        if not code_path:
            return file or Document("", error="הקובץ לא נמצא")
        if file:
            room, budget = room - sum(len(b.data) for b in file.blobs), budget - file.tokens
        code = read_document(self.files.path(code_path), "code.zip", room, budget)
        code.name = "GitHub"
        return together(file, code) if file else code

    def _review_one(self, a: Assignment, reviewer: SubmissionReviewer, sid: int, questions: Document | None,
                    solution: Document | None) -> bool:
        """Review one submission and save the AI's suggestion, or the error. Returns False if it failed.
        The suggestion for a pair is saved for both. If a second check fails, the earlier suggestion stays."""
        sub = self.assignments.get_submission(sid)
        rows = self.assignments.pair_ids(sub)
        doc = self._read(sub.file_path, sub.file_name, sub.code_path, tuple(d for d in (questions, solution) if d))
        try:
            if not doc.readable:
                raise LLMError(doc.error or "לא הצלחתי לקרוא את הקובץ")
            r = reviewer.review(a, a.ai_guidelines, solution, doc, questions, sub.repos, pair=len(rows) > 1, history=sub.history)
        except Exception as err:  # one submission that can't be checked doesn't stop the others
            problem = str(err)[:300]
            if not isinstance(err, LLMError):
                problem = "משהו השתבש בבדיקה"
                log.exception("submission %s wasn't checked", sid)
            self.db.executemany(
                "UPDATE submissions SET ai_error = ?, ai_grade = CASE WHEN abs(ai_at) >= submitted_at THEN ai_grade END, "
                "ai_at = CASE WHEN ai_grade IS NOT NULL AND abs(ai_at) >= submitted_at THEN abs(ai_at) ELSE ? END WHERE id = ?",
                [(problem, self.clock(), row) for row in rows])
            return False
        read = WhatWasRead(doc.files, tuple(n.short() for n in doc.missed), tuple(n.short() for n in doc.skipped), sizes(doc))
        self.db.executemany(
            "UPDATE submissions SET ai_grade = ?, ai_reason = ?, ai_feedback = ?, ai_summary = ?, ai_off_topic = ?, "
            "ai_deductions = ?, ai_checks = ?, ai_read = ?, ai_alert = ?, ai_weak = ?, ai_error = '', ai_at = ? WHERE id = ?",
            [(r.grade, r.reason, r.feedback, r.summary, int(r.off_topic), saved_as(r.deductions), saved_as(r.checks),
              saved_as([read]), r.alert, int(r.weak), self.clock(), row) for row in rows])
        return True

    def _finish(self, assignment_id: int, job: int, failures: int, problems: list[str]) -> None:
        """Mark the check as done (with what went wrong on the way), or as failed if no submission got a suggestion."""
        reviewed = self.db.execute("SELECT COUNT(*) FROM submissions WHERE assignment_id = ? AND ai_grade IS NOT NULL",
                                   (assignment_id,)).fetchone()[0]
        if failures and not reviewed:
            status, error = "failed", "ה-AI לא הצליח לבדוק אף הגשה. נסה שוב בעוד כמה דקות"
        else:
            if failures:
                problems = ["הגשה אחת לא נבדקה" if failures == 1 else f"{failures} הגשות לא נבדקו", *problems]
            status, error = "done", ". ".join(problems)
        self.db.execute("UPDATE assignments SET ai_status = ?, ai_error = ? WHERE id = ? AND ai_job = ?",
                        (status, error, assignment_id, job))
        self.db.commit()

    def _compare_class(self, a: Assignment, provider: LLMProvider) -> None:
        """Add the class-comparison note to each reviewed submission: from the summaries, and from the sizes that were
        measured (a README much shorter than usual). If it fails, the suggestions are kept without notes."""
        works = self._works(self.db.execute(
            "SELECT id, student_id, partner_id, ai_summary, ai_grade FROM submissions WHERE assignment_id = ? "
            "AND ai_grade IS NOT NULL AND ai_summary != ''", (a.id,)))
        keys = {f"h{i + 1}": work for i, work in enumerate(works)}  # anonymous keys, no ids from the DB
        measured = unusual([self.assignments.get_submission(work[0]["id"]).ai_read.sizes for work in works])
        try:
            notes = ClassComparer(provider).compare(a, [
                Work(key, work[0]["ai_summary"], work[0]["ai_grade"], tuple(found), pair=len(work) > 1)
                for (key, work), found in zip(keys.items(), measured)])
        except LLMError as err:
            log.warning("class comparison failed: %s", err)
            return
        self.db.executemany("UPDATE submissions SET ai_class_note = ? WHERE id = ?",
                            [(notes.get(key, ""), row["id"]) for key, work in keys.items() for row in work])

    def _flag_submissions(self, assignment_id: int) -> None:
        """What the lecturer should look at: a submission that talks to the checker, one that looks copied, and one that
        isn't about the assignment. Copying is found by comparing the texts of every two submissions, with no AI."""
        works = self._works(self.db.execute(
            "SELECT s.id, s.student_id, s.partner_id, s.file_path, s.file_name, s.code_path, s.ai_off_topic, s.ai_alert, "
            "u.name FROM submissions s JOIN users u ON u.id = s.student_id WHERE s.assignment_id = ? ORDER BY s.id",
            (assignment_id,)))
        names = [" ו".join(row["name"] for row in work) for work in works]
        notes = []
        for work in works:
            alert, off_topic = work[0]["ai_alert"], work[0]["ai_off_topic"]
            notes.append([ALERT + alert.replace("\n", ", ")] if alert else [])
            notes[-1] += ["נראה שההגשה לא קשורה למטלה"] if off_topic else []
        prints = self._fingerprints(works, self._given_text(assignment_id))
        for i, x in prints.items():
            for j, y in prints.items():
                if i < j and (score := similarity(x, y)) >= SIMILAR_AT:
                    notes[i].append(f"דומה מאוד להגשה של {names[j]} ({round(score * 100)}%)")
                    notes[j].append(f"דומה מאוד להגשה של {names[i]} ({round(score * 100)}%)")
        self.db.executemany("UPDATE submissions SET ai_flag = ? WHERE id = ?",
                            [("\n".join(flags), row["id"]) for flags, work in zip(notes, works) for row in work])
        self.db.commit()

    def _given_text(self, assignment_id: int) -> set[int]:
        """The 5-word runs that every student got: the instructions, the attached file (it may hold code to start from) and
        the solutions. They don't count as copying."""
        a = self.assignments.get(assignment_id)
        common = shingles(a.description)
        for path, name in ((a.file_path, a.file_name), (a.ai_solution_path, a.ai_solution_name),
                           (a.solution_path, a.solution_name)):
            if path:
                common |= shingles(read_document(self.files.path(path), name).text)
        return common

    def _fingerprints(self, works, common: set[int]) -> dict[int, set[int]]:
        """The 5-word runs of each work, minus the ones that everybody got.
        Submissions with fewer than MIN_SHINGLES runs are left out (too short to compare)."""
        prints = {}
        for i, work in enumerate(works):
            sub = work[0]
            grams = shingles(self._read(sub["file_path"], sub["file_name"], sub["code_path"]).text) - common
            if len(grams) >= MIN_SHINGLES:
                prints[i] = grams
        return prints

    # ----- approving -----
    @staticmethod
    def student_feedback(sub) -> str:
        """The feedback that goes to the student when the lecturer approves (see Submission.ai_student_feedback)."""
        return sub.ai_student_feedback

    def approve(self, submission_id: int) -> None:
        """Turn the AI's suggestion into the grade. Feedback the lecturer already wrote is kept."""
        sub = self.assignments.get_submission(submission_id)
        if sub.ai_grade is None:
            raise ValidationError("אין הצעה של ה-AI להגשה הזו")
        feedback = sub.feedback.strip() or self.student_feedback(sub)
        self.assignments.grade(submission_id, str(sub.ai_grade), feedback)

    def approve_all(self, assignment_id: int) -> int:
        """Approve the suggestions for all submissions that don't have a grade yet. A grade the lecturer already gave doesn't change."""
        ids = [r[0] for r in self.db.execute(
            "SELECT id FROM submissions WHERE assignment_id = ? AND grade IS NULL AND ai_grade IS NOT NULL "
            "AND abs(ai_at) >= submitted_at", (assignment_id,))]
        for sid in ids:
            self.approve(sid)
        return len(ids)


# ---------- background thread ----------
class AIGradingRunner:
    """A thread separate from the recordings one, so grading doesn't wait for a 90-minute transcription."""

    # Nobody waits in front of the screen, and the simplest model grades much worse, so it is worth waiting for a good one.
    # A big project also takes a model a few minutes to read
    PATIENT = {"timeout_seconds": 300, "patience_seconds": 120}

    def __init__(self, db_path: str, files: FileStore, provider_factory, delay: float = 4.0):
        self.db_path = db_path
        self.files = files
        self.provider_factory = provider_factory
        self.delay = delay
        self.jobs: "queue.Queue[tuple[int, int]]" = queue.Queue()
        self.thread = threading.Thread(target=self._run, name="ai-grading", daemon=True)

    def start(self) -> None:
        """Queue the checks left running from the previous run, then start the thread."""
        from ..db import connect

        conn = connect(self.db_path)
        try:
            for job in AIGradingService(conn, self.files).pending_jobs():
                self.jobs.put(job)
        finally:
            conn.close()
        self.thread.start()

    def enqueue(self, assignment_id: int, job: int) -> None:
        """Queue a check."""
        self.jobs.put((assignment_id, job))

    def _run(self) -> None:
        """The thread's loop: take the next check and run it. Any error marks the check as failed."""
        from ..db import connect

        while True:
            assignment_id, job = self.jobs.get()
            conn = connect(self.db_path)
            try:
                service = AIGradingService(conn, self.files)
                try:
                    provider = self.provider_factory(**self.PATIENT)
                except LLMError as err:
                    conn.execute("UPDATE assignments SET ai_status = 'failed', ai_error = ? WHERE id = ? AND ai_job = ?",
                                 (str(err), assignment_id, job))
                    conn.commit()
                    continue
                service.run(assignment_id, job, provider, self.delay)
            except Exception:  # the background thread doesn't die because of one submission
                log.exception("AI grading failed")
                conn.execute("UPDATE assignments SET ai_status = 'failed', ai_error = 'משהו השתבש בבדיקה. נסה שוב' "
                             "WHERE id = ? AND ai_job = ?", (assignment_id, job))
                conn.commit()
            finally:
                conn.close()


def start_grading_runner(app) -> None:
    """Called from create_app. Under the debug reloader, only the inner process runs the thread."""
    import os

    debug = app.debug or os.environ.get("FLASK_DEBUG") == "1"
    if debug and os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return
    from .llm import GeminiProvider

    cfg = app.config
    runner = AIGradingRunner(
        cfg["DATABASE"], FileStore(cfg["UPLOAD_DIR"]),
        lambda **options: GeminiProvider(cfg["GEMINI_API_KEY"], cfg["GEMINI_MODEL"], cfg["GEMINI_FALLBACK_MODELS"], **options),
        delay=float(cfg.get("AI_GRADING_DELAY", 4.0)),
    )
    runner.start()
    app.extensions["grading_runner"] = runner
