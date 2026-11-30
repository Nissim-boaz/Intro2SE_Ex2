"""Grading assignments with AI.

The AI only suggests: a grade, a reason for the lecturer and constructive feedback for the student. Nothing reaches
the student until the lecturer approves and publishes. After all submissions are reviewed, one pass over the whole
class adds a note to each student relative to the class (no names), and a local text-similarity check flags
submissions that look copied, for the lecturer only.

The prompts are in Hebrew on purpose: the answers are shown to Hebrew-speaking users.
"""
from __future__ import annotations

import json
import logging
import queue
import sqlite3
import threading
from pathlib import Path
import time
from dataclasses import dataclass
from typing import Callable

from ..errors import NotFound, ValidationError
from .assignments import Assignment, AssignmentService
from .content import FileStore
from .documents import Document, read_document, shingles, similarity
from .llm import LLMError, LLMProvider

log = logging.getLogger(__name__)

SIMILAR_AT = 0.5            # half of the 5-word runs in common: almost surely not by chance
MIN_SHINGLES = 60           # a submission that is too short isn't checked for similarity
MAX_SOLUTION_CHARS = 30_000


@dataclass
class Review:
    """The AI's suggestion for one submission."""

    grade: int
    reason: str      # for the lecturer: why this grade
    feedback: str    # for the student: constructive feedback
    summary: str     # a short summary of what was submitted, for the class comparison
    off_topic: bool
    deductions: tuple = ()  # ((points, reason), ...): what points were taken off for, for the student


class SubmissionReviewer:
    """One submission -> a suggested grade, a reason and feedback."""

    PROMPT = """אתה עוזר הוראה שבודק מטלה בקורס אוניברסיטאי. כתוב בעברית טבעית וברורה.

המטלה: {title}
ההנחיות שקיבלו הסטודנטים:
{description}

קובץ המטלה (השאלות עצמן, אם יש):
{assignment_file}

דגשים לבדיקה מהמרצה (אם יש, הם קובעים):
{guidelines}

פתרון לדוגמה מהמרצה (אם יש, השתמש בו כקנה מידה ולא כתשובה היחידה הנכונה):
{solution}

ההגשה של הסטודנט (קובץ {file_type}):
{submission}
{attached}
החזר JSON בלבד במבנה:
{{"grade": מספר שלם 0 עד 100,
  "reason": "2 עד 4 משפטים למרצה: מה טוב, מה חסר, ולמה הציון הזה",
  "feedback": "משוב בונה לסטודנט, בגוף שני, 3 עד 6 משפטים: מה עשה טוב ומה כדאי לשפר בפעם הבאה. מכבד ולא מתנשא, בלי לציין את הציון",
  "deductions": [{{"points": מספר הנקודות שירדו, "reason": "משפט קצר בגוף שני: על מה ירדו, למשל 'לא צירפת דיאגרמת רצף'"}}],
  "summary": "שני משפטים שמתארים מה הסטודנט הגיש ואיזו גישה בחר",
  "off_topic": true אם ההגשה לא קשורה בכלל למטלה, אחרת false}}

ב-deductions פרט כל הורדה בנפרד, כך שסכום הנקודות יהיה 100 פחות הציון. בציון 100 החזר רשימה ריקה.
אם המרצה נתן דגשים עם ניקוד, הורד לפיהם.
אל תמציא דברים שלא מופיעים בהגשה. אם ההגשה ריקה או לא קריאה, תן ציון 0 והסבר.
הגשה בכתב יד או סרוקה היא תקינה: קרא אותה בעיון ואל תוריד נקודות על כתב היד, על איכות הסריקה או על העיצוב.
בדוק כל שאלה לגופה. פתרון נכון ומלא מקבל את מלוא הנקודות גם אם הוא קצר או כתוב בדרך אחרת מהפתרון לדוגמה."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def review(self, assignment: Assignment, guidelines: str, solution: Document | None,
               submission: Document, assignment_file: Document | None = None) -> Review:
        """Build the prompt, ask the model, and check its answer.

        The assignment's own file (the questions), the submission and the sample solution are each sent as the file
        itself when possible (PDFs, images), so the model reads formulas and handwriting directly. The prompt lists
        the attached files in order, so the model knows which is which. Only the file type is sent, not its name,
        because names often hold student ID numbers.
        """
        attached = [(label, doc) for label, doc in (("קובץ המטלה", assignment_file), ("ההגשה של הסטודנט", submission),
                                                    ("הפתרון לדוגמה", solution)) if doc and doc.attached]
        prompt = self.PROMPT.format(
            title=assignment.title,
            description=assignment.description or "(אין הנחיות כתובות)",
            assignment_file=self._part(assignment_file, "(אין)"),
            guidelines=guidelines.strip() or "(אין)",
            solution=self._part(solution, "(אין)", MAX_SOLUTION_CHARS),
            file_type=Path(submission.name).suffix.lstrip(".").upper() or "ללא סיומת",
            submission=self._part(submission, "(ריק)"),
            attached=("\nהקבצים המצורפים לבקשה, לפי הסדר: " + ", ".join(label for label, _ in attached) + ".\n")
            if attached else "",
        )
        files = [blob for _, doc in attached for blob in doc.blobs]
        data = self.provider.generate_json(prompt, files=files) if files else self.provider.generate_json(prompt)
        try:
            grade = max(0, min(100, int(round(float(data.get("grade", 0))))))
        except (TypeError, ValueError):
            raise LLMError("ה-AI לא החזיר ציון תקין")
        return Review(grade, str(data.get("reason", "")).strip(), str(data.get("feedback", "")).strip(),
                      str(data.get("summary", "")).strip(), bool(data.get("off_topic")),
                      tuple(fit_deductions(self._deductions(data.get("deductions"))[:10], 100 - grade)))

    @staticmethod
    def _part(doc: Document | None, empty: str, limit: int | None = None) -> str:
        """What the prompt says about one document: points to the attached file, or gives its text."""
        if doc is None:
            return empty
        if doc.attached:
            return "(מצורף כקובץ. קרא אותו מהקובץ עצמו, כולל נוסחאות וכתב יד)"
        return (doc.text[:limit] if limit else doc.text) or empty

    @staticmethod
    def _deductions(raw) -> list[tuple[float, str]]:
        """(points, reason) for each well-formed deduction. Bad items are skipped."""
        deductions = []
        for d in raw or []:
            try:
                points, reason = abs(float(d.get("points", 0))), str(d.get("reason", "")).strip()
            except (AttributeError, TypeError, ValueError):
                continue
            if points and reason:
                deductions.append((round(points, 1), reason[:300]))
        return deductions


def fit_deductions(deductions: list[tuple[float, str]], target: int) -> list[tuple[float, str]]:
    """Make the deductions add up to exactly 100 - grade, so what the student reads matches their grade.

    The prompt asks the model for this, but it doesn't always do it (a grade of 30 came back with 90 points
    of deductions). The grade wins: the points are scaled to the target and rounded to whole numbers, with the
    leftover points going to the items rounded down the most. A grade of 100 has no deductions.
    """
    total = sum(points for points, _ in deductions)
    if not deductions or abs(total - target) < 0.5:
        return deductions
    if target <= 0:
        return []
    scaled = [points * target / total for points, _ in deductions]
    whole = [int(s) for s in scaled]
    left = target - sum(whole)
    for i in sorted(range(len(scaled)), key=lambda i: scaled[i] - whole[i], reverse=True)[:left]:
        whole[i] += 1
    return [(float(w), reason) for w, (_, reason) in zip(whole, deductions) if w > 0]


class ClassComparer:
    """One pass over the whole class: a short note for each student relative to the others, with no names
    and without revealing other students' work.
    """

    PROMPT = """אלה תקצירים של כל ההגשות במטלה "{title}", כל אחת עם מזהה וציון מוצע.

{items}

לכל הגשה, כתוב לסטודנט משפט אחד או שניים בעברית שממקמים את העבודה ביחס לכיתה, רק אם יש משהו שבאמת בולט:
למשל "בשונה מרוב הכיתה, לא צירפת דיאגרמת רצף" או "הפתרון שלך מקורי יותר מרוב ההגשות".
אל תזכיר שמות, מזהים או עבודות של סטודנטים אחרים, ואל תזכיר ציונים. אם אין משהו בולט, החזר מחרוזת ריקה.

החזר JSON בלבד: {{"notes": {{"מזהה": "הערה או מחרוזת ריקה"}}}}"""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def compare(self, title: str, items: list[tuple[str, str, int]]) -> dict[str, str]:
        """items: (anonymous key, summary, grade). Returns {key: note} only for notes that aren't empty."""
        if len(items) < 3:  # without a class there is nothing to compare to
            return {}
        lines = "\n".join(f"[{key}] ציון {grade}: {summary}" for key, summary, grade in items)
        data = self.provider.generate_json(self.PROMPT.format(title=title, items=lines))
        notes = data.get("notes") or {}
        return {str(k): str(v).strip() for k, v in notes.items() if str(v).strip()}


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
        or whose review failed (Gemini busy, for example), so running the check again picks them up."""
        rows = self.db.execute(
            "SELECT s.id FROM submissions s JOIN assignments a ON a.id = s.assignment_id "
            "JOIN enrollments e ON e.user_id = s.student_id AND e.course_id = a.course_id AND e.role = 'student' "
            "WHERE s.assignment_id = ? AND (s.ai_at = 0 OR s.ai_at < s.submitted_at "
            "OR (s.ai_grade IS NULL AND s.ai_error != '')) ORDER BY s.id",
            (assignment_id,))
        return [r[0] for r in rows]

    def request(self, assignment_id: int, redo: bool = False) -> int:
        """Start a check in the background. Returns a job number: the result of a cancelled or replaced request is thrown away.
        redo=True reviews again the submissions already reviewed.
        """
        a = self.assignments.get(assignment_id)
        if a.ai_status == "running":
            return a.ai_job
        if redo:
            self.db.execute("UPDATE submissions SET ai_at = 0 WHERE assignment_id = ?", (assignment_id,))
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
        solution = (read_document(self.files.path(a.ai_solution_path), a.ai_solution_name)
                    if a.ai_solution_path else None)
        questions = read_document(self.files.path(a.file_path), a.file_name) if a.file_path else None
        reviewer = SubmissionReviewer(provider)
        failures = 0
        for sid in self.to_review(assignment_id):
            if not self._current(assignment_id, job):
                return  # cancelled, or a new check started
            if not self._review_one(a, solution, reviewer, sid, questions):
                failures += 1
            self.db.execute("UPDATE assignments SET ai_done = ai_done + 1 WHERE id = ? AND ai_job = ?",
                            (assignment_id, job))
            self.db.commit()
            if delay:
                time.sleep(delay)
        if not self._current(assignment_id, job):
            return
        self._compare_class(a, provider)
        self._flag_similar(assignment_id)
        self._finish(assignment_id, job, failures)

    def _review_one(self, a: Assignment, solution: Document | None, reviewer: "SubmissionReviewer", sid: int,
                    questions: Document | None = None) -> bool:
        """Review one submission and save the AI's suggestion, or the error. Returns False if it failed."""
        sub = self.assignments.get_submission(sid)
        doc = read_document(self.files.path(sub.file_path), sub.file_name)
        try:
            if not doc.readable:
                raise LLMError(doc.error or "לא הצלחתי לקרוא את הקובץ")
            r = reviewer.review(a, a.ai_guidelines, solution, doc, questions)
        except LLMError as err:
            self.db.execute("UPDATE submissions SET ai_grade = NULL, ai_error = ?, ai_at = ? WHERE id = ?",
                            (str(err)[:300], self.clock(), sid))
            return False
        self.db.execute(
            "UPDATE submissions SET ai_grade = ?, ai_reason = ?, ai_feedback = ?, ai_summary = ?, "
            "ai_off_topic = ?, ai_deductions = ?, ai_error = '', ai_at = ? WHERE id = ?",
            (r.grade, r.reason, r.feedback, r.summary, int(r.off_topic),
             json.dumps([{"points": p, "reason": t} for p, t in r.deductions], ensure_ascii=False),
             self.clock(), sid))
        return True

    def _finish(self, assignment_id: int, job: int, failures: int) -> None:
        """Mark the check as done (with how many failed), or as failed if no submission got a suggestion."""
        reviewed = self.db.execute("SELECT COUNT(*) FROM submissions WHERE assignment_id = ? AND ai_grade IS NOT NULL",
                                   (assignment_id,)).fetchone()[0]
        if failures and not reviewed:
            status, error = "failed", "ה-AI לא הצליח לבדוק אף הגשה. נסה שוב בעוד כמה דקות"
        else:
            status, error = "done", f"{failures} הגשות לא נבדקו" if failures else ""
        self.db.execute("UPDATE assignments SET ai_status = ?, ai_error = ? WHERE id = ? AND ai_job = ?",
                        (status, error, assignment_id, job))
        self.db.commit()

    def _compare_class(self, a: Assignment, provider: LLMProvider) -> None:
        """Add the class-comparison note to each reviewed submission. If it fails, the suggestions are kept without notes."""
        rows = self.db.execute("SELECT id, ai_summary, ai_grade FROM submissions WHERE assignment_id = ? "
                               "AND ai_grade IS NOT NULL AND ai_summary != ''", (a.id,)).fetchall()
        keys = {f"h{i + 1}": r[0] for i, r in enumerate(rows)}  # anonymous keys, no ids from the DB
        try:
            notes = ClassComparer(provider).compare(a.title, [(k, r[1], r[2]) for k, r in zip(keys, rows)])
        except LLMError as err:
            log.warning("class comparison failed: %s", err)
            return
        for key, sid in keys.items():
            self.db.execute("UPDATE submissions SET ai_class_note = ? WHERE id = ?", (notes.get(key, ""), sid))

    def _flag_similar(self, assignment_id: int) -> None:
        """Text similarity between every pair of submissions, with no AI. Runs that also appear in the instructions
        or the solution don't count. Off-topic submissions are flagged too.
        """
        a = self.assignments.get(assignment_id)
        common = shingles(a.description)
        if a.ai_solution_path:
            common |= shingles(read_document(self.files.path(a.ai_solution_path), a.ai_solution_name).text)
        subs = self.db.execute(
            "SELECT s.id, s.file_path, s.file_name, s.ai_off_topic, u.name FROM submissions s "
            "JOIN users u ON u.id = s.student_id WHERE s.assignment_id = ?", (assignment_id,)).fetchall()
        prints = self._fingerprints(subs, common)
        flags: dict[int, list[str]] = {s["id"]: [] for s in subs}
        names = {s["id"]: s["name"] for s in subs}
        ids = list(prints)
        for i, x in enumerate(ids):
            for y in ids[i + 1:]:
                score = similarity(prints[x], prints[y])
                if score >= SIMILAR_AT:
                    flags[x].append(f"דומה מאוד להגשה של {names[y]} ({round(score * 100)}%)")
                    flags[y].append(f"דומה מאוד להגשה של {names[x]} ({round(score * 100)}%)")
        for s in subs:
            notes = flags[s["id"]] + (["נראה שההגשה לא קשורה למטלה"] if s["ai_off_topic"] else [])
            self.db.execute("UPDATE submissions SET ai_flag = ? WHERE id = ?", ("\n".join(notes), s["id"]))
        self.db.commit()

    def _fingerprints(self, subs, common: set) -> dict[int, set]:
        """Each submission's 5-word runs, minus the ones from the instructions or the solution.
        Submissions with fewer than MIN_SHINGLES runs are left out (too short to compare)."""
        prints = {}
        for s in subs:
            grams = shingles(read_document(self.files.path(s["file_path"]), s["file_name"]).text) - common
            if len(grams) >= MIN_SHINGLES:
                prints[s["id"]] = grams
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
            "AND ai_at >= submitted_at", (assignment_id,))]
        for sid in ids:
            self.approve(sid)
        return len(ids)


# ---------- background thread ----------
class AIGradingRunner:
    """A thread separate from the recordings one, so grading doesn't wait for a 90-minute transcription."""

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
                    provider = self.provider_factory()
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
        lambda: GeminiProvider(cfg["GEMINI_API_KEY"], cfg["GEMINI_MODEL"], cfg["GEMINI_FALLBACK_MODELS"]),
        delay=float(cfg.get("AI_GRADING_DELAY", 4.0)),
    )
    runner.start()
    app.extensions["grading_runner"] = runner
