"""Assignments: the lecturer publishes an assignment, the student submits a file, and the lecturer gives a grade
and a comment that only that student sees."""
from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from ..errors import NotFound, ValidationError
from .content import FileStore
from ..models import User

MAX_GRADE = 100
HEBREW_MONTHS = ["ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני",
                 "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר"]


def parse_due(value: str) -> float:
    """'2026-11-25T23:59' from a datetime-local field (local time) -> a timestamp."""
    try:
        return datetime.fromisoformat((value or "").strip()).timestamp()
    except ValueError:
        raise ValidationError("צריך לבחור תאריך ושעה להגשה")


def when_he(ts: float, now: float | None = None) -> str:
    """A timestamp -> 'היום, 14:05', 'מחר, 23:59' or '25 בנובמבר, 23:59'. The year shows only when it isn't the current year."""
    dt = datetime.fromtimestamp(ts)
    today = datetime.fromtimestamp(now if now is not None else time.time()).date()
    days = (dt.date() - today).days
    named = {0: "היום", -1: "אתמול", 1: "מחר"}
    if days in named:
        return f"{named[days]}, {dt:%H:%M}"
    date = f"{dt.day} ב{HEBREW_MONTHS[dt.month - 1]}" + (f" {dt.year}" if dt.year != today.year else "")
    return f"{date}, {dt:%H:%M}"


def left_he(seconds: float) -> str:
    """How long is left until the due date, in natural Hebrew ("עוד שעתיים", "עוד 3 ימים")."""
    if seconds <= 0:
        return "המועד עבר"
    hours = seconds / 3600
    if hours < 1:
        return "פחות משעה"
    if hours < 24:
        n = int(hours)
        return {1: "עוד שעה", 2: "עוד שעתיים"}.get(n, f"עוד {n} שעות")
    n = int(hours // 24)
    return {1: "עוד יום", 2: "עוד יומיים"}.get(n, f"עוד {n} ימים")


@dataclass(frozen=True)
class Assignment:
    """An assignment, with its AI-check settings and the optional official solution."""

    id: int
    course_id: int
    title: str
    description: str
    due_at: float
    file_path: str
    file_name: str
    created_at: str
    grades_published: bool = False
    ai_guidelines: str = ""
    ai_solution_path: str = ""
    ai_solution_name: str = ""
    ai_status: str = ""      # '' | running | done | failed | cancelled
    ai_error: str = ""
    ai_job: int = 0
    ai_done: int = 0
    ai_total: int = 0
    solution_path: str = ""
    solution_name: str = ""
    solution_published: bool = False   # students see the solution, and submission is closed

    @property
    def due_input(self) -> str:
        """The value for the datetime-local field in the edit form."""
        return datetime.fromtimestamp(self.due_at).strftime("%Y-%m-%dT%H:%M")

    @classmethod
    def from_row(cls, r) -> "Assignment":
        return cls(r["id"], r["course_id"], r["title"], r["description"], r["due_at"],
                   r["file_path"], r["file_name"], r["created_at"], bool(r["grades_published"]),
                   r["ai_guidelines"], r["ai_solution_path"], r["ai_solution_name"], r["ai_status"], r["ai_error"],
                   r["ai_job"], r["ai_done"], r["ai_total"],
                   r["solution_path"], r["solution_name"], bool(r["solution_published"]))


@dataclass(frozen=True)
class Submission:
    """A student's submission, with the grade, the appeal and the AI's suggestion."""

    id: int
    assignment_id: int
    student_id: int
    file_path: str
    file_name: str
    submitted_at: float
    grade: int | None
    feedback: str
    late: bool
    published: bool = False        # the lecturer published the assignment's grades
    appeal_status: str = ""        # '' | pending | accepted | rejected
    appeal_text: str = ""
    appeal_reply: str = ""
    original_grade: int | None = None
    ai_grade: int | None = None
    ai_reason: str = ""
    ai_feedback: str = ""
    ai_class_note: str = ""
    ai_flag: str = ""
    ai_error: str = ""
    ai_at: float = 0.0
    ai_deductions: tuple = ()   # ((points, reason), ...), e.g. ((10, "לא צירפת דיאגרמת רצף"),)

    @property
    def ai_student_feedback(self) -> str:
        """The feedback the AI suggests sending the student: constructive feedback, what points were taken off for,
        and a note relative to the class.
        """
        parts = [self.ai_feedback.strip()]
        if self.ai_deductions:
            lines = "\n".join(f"• {points:g} נקודות: {reason}" for points, reason in self.ai_deductions)
            parts.append("על מה ירדו נקודות:\n" + lines)
        if self.ai_class_note.strip():
            parts.append("ביחס לכיתה: " + self.ai_class_note.strip())
        return "\n\n".join(p for p in parts if p)

    @property
    def ai_ready(self) -> bool:
        """There is an AI suggestion, and it is for the current file (not an earlier submission)."""
        return self.ai_grade is not None and self.ai_at >= self.submitted_at

    @property
    def graded(self) -> bool:
        return self.grade is not None

    @property
    def grade_visible(self) -> bool:
        """The student sees the grade and comment only after the lecturer publishes the grades to everyone."""
        return self.graded and self.published

    @property
    def can_appeal(self) -> bool:
        """The grade is visible and there is no appeal yet."""
        return self.grade_visible and not self.appeal_status

    @classmethod
    def from_row(cls, r) -> "Submission":
        return cls(r["id"], r["assignment_id"], r["student_id"], r["file_path"], r["file_name"],
                   r["submitted_at"], r["grade"], r["feedback"], bool(r["late"]), bool(r["published"]),
                   r["appeal_status"], r["appeal_text"], r["appeal_reply"], r["original_grade"],
                   r["ai_grade"], r["ai_reason"], r["ai_feedback"], r["ai_class_note"], r["ai_flag"], r["ai_error"],
                   r["ai_at"], _deductions(r["ai_deductions"]))


def _deductions(raw: str) -> tuple:
    """The deductions saved as JSON -> ((points, reason), ...). Bad data gives ()."""
    import json

    try:
        return tuple((float(d["points"]), str(d["reason"])) for d in json.loads(raw or "[]"))
    except (ValueError, TypeError, KeyError):
        return ()


# `late` is computed against the current due date, so an extension the lecturer gives also fixes submissions already sent
_SUBMISSION_SQL = (
    "SELECT s.*, s.submitted_at > a.due_at AS late, a.grades_published AS published FROM submissions s "
    "JOIN assignments a ON a.id = s.assignment_id"
)


class AssignmentService:
    """Assignments, submissions, grading, appeals, the official solution, and 0 for not submitting."""

    def __init__(self, db: sqlite3.Connection, files: FileStore, clock: Callable[[], float] = time.time):
        self.db = db
        self.files = files
        self.clock = clock

    # ---------- assignments (lecturer) ----------
    def list(self, course_id: int) -> list[Assignment]:
        """The course's assignments by due date."""
        rows = self.db.execute("SELECT * FROM assignments WHERE course_id = ? ORDER BY due_at, id", (course_id,))
        return [Assignment.from_row(r) for r in rows]

    def get(self, assignment_id: int) -> Assignment:
        """The assignment, or NotFound."""
        row = self.db.execute("SELECT * FROM assignments WHERE id = ?", (assignment_id,)).fetchone()
        if row is None:
            raise NotFound("המטלה לא נמצאה")
        return Assignment.from_row(row)

    def create(self, course_id: int, title: str, description: str, due: str,
               file_name: str = "", upload=None) -> Assignment:
        """Publish an assignment, with an optional attached file."""
        title = self._title(title)
        due_at = parse_due(due)
        rel = self.files.save_stream(f"assignments/{course_id}", file_name, upload) if file_name else ""
        cur = self.db.execute(
            "INSERT INTO assignments (course_id, title, description, due_at, file_path, file_name) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (course_id, title, description.strip(), due_at, rel, file_name if rel else ""),
        )
        self.db.commit()
        return self.get(cur.lastrowid)

    def update(self, assignment_id: int, title: str, description: str, due: str,
               file_name: str = "", upload=None, remove_file: bool = False) -> Assignment:
        """Change the assignment. A new file replaces the old one; remove_file deletes it."""
        current = self.get(assignment_id)
        title = self._title(title)
        due_at = parse_due(due)
        path, name = current.file_path, current.file_name
        if file_name or remove_file:  # a new file replaces the old one, and "remove" deletes it
            self.files.delete(path)
            path, name = "", ""
        if file_name:
            path = self.files.save_stream(f"assignments/{current.course_id}", file_name, upload)
            name = file_name
        self.db.execute(
            "UPDATE assignments SET title = ?, description = ?, due_at = ?, file_path = ?, file_name = ? WHERE id = ?",
            (title, description.strip(), due_at, path, name, assignment_id),
        )
        self.db.commit()
        return self.get(assignment_id)

    def delete(self, assignment_id: int) -> None:
        """Delete the assignment and all its files (attachment, submissions and solutions)."""
        current = self.get(assignment_id)
        for (rel,) in self.db.execute("SELECT file_path FROM submissions WHERE assignment_id = ?", (assignment_id,)):
            self.files.delete(rel)
        self.files.delete(current.file_path)
        self.files.delete(current.ai_solution_path)
        self.files.delete(current.solution_path)
        self.db.execute("DELETE FROM assignments WHERE id = ?", (assignment_id,))
        self.db.commit()

    # ---------- solution for students (optional) ----------
    def save_solution(self, assignment_id: int, file_name: str, upload) -> Assignment:
        """Upload or replace the official solution. Students don't see it until the lecturer publishes it."""
        a = self.get(assignment_id)
        if not file_name:
            raise ValidationError("בחר קובץ עם הפתרון")
        rel = self.files.save_stream(f"assignments/{a.course_id}/solutions", file_name, upload)
        self.files.delete(a.solution_path)
        self.db.execute("UPDATE assignments SET solution_path = ?, solution_name = ? WHERE id = ?",
                        (rel, file_name, assignment_id))
        self.db.commit()
        return self.get(assignment_id)

    def remove_solution(self, assignment_id: int) -> None:
        """Delete the official solution (and unpublish it)."""
        self.files.delete(self.get(assignment_id).solution_path)
        self.db.execute("UPDATE assignments SET solution_path = '', solution_name = '', solution_published = 0 "
                        "WHERE id = ?", (assignment_id,))
        self.db.commit()

    def set_solution_published(self, assignment_id: int, published: bool) -> None:
        """Publishing is allowed only after the due date, and it closes submission so a late student can't copy from the solution."""
        a = self.get(assignment_id)
        if published and not a.solution_path:
            raise ValidationError("קודם העלה קובץ עם הפתרון")
        if published and self.clock() <= a.due_at:
            raise ValidationError("אפשר לפרסם את הפתרון רק אחרי מועד ההגשה")
        self.db.execute("UPDATE assignments SET solution_published = ? WHERE id = ?", (int(published), assignment_id))
        self.db.commit()

    # ---------- 0 for students who did not submit ----------
    def zeros(self, assignment_id: int) -> set[int]:
        """The students who got 0 for not submitting."""
        return {r[0] for r in self.db.execute(
            "SELECT student_id FROM assignment_zeros WHERE assignment_id = ?", (assignment_id,))}

    def my_zeros(self, course_id: int, student_id: int) -> set[int]:
        """The assignments where the student got 0 for not submitting, only after the grades were published."""
        return {r[0] for r in self.db.execute(
            "SELECT z.assignment_id FROM assignment_zeros z JOIN assignments a ON a.id = z.assignment_id "
            "WHERE a.course_id = ? AND z.student_id = ? AND a.grades_published = 1", (course_id, student_id))}

    def set_zero(self, assignment_id: int, student_id: int, on: bool) -> None:
        """Give a student who didn't submit 0, or take it back. Only after the due date."""
        self._require_past(assignment_id)
        if not on:
            self.db.execute("DELETE FROM assignment_zeros WHERE assignment_id = ? AND student_id = ?",
                            (assignment_id, student_id))
        else:
            if student_id not in {u.id for u, sub in self.roster(assignment_id) if sub is None}:
                raise ValidationError("אפשר לרשום 0 רק לסטודנט בקורס שלא הגיש")
            self.db.execute("INSERT OR IGNORE INTO assignment_zeros (assignment_id, student_id) VALUES (?, ?)",
                            (assignment_id, student_id))
        self.db.commit()

    def zero_all_missing(self, assignment_id: int) -> int:
        """Give 0 to every student who didn't submit and doesn't have a 0 yet. Returns how many."""
        self._require_past(assignment_id)
        missing = {u.id for u, sub in self.roster(assignment_id) if sub is None} - self.zeros(assignment_id)
        self.db.executemany("INSERT INTO assignment_zeros (assignment_id, student_id) VALUES (?, ?)",
                            [(assignment_id, sid) for sid in missing])
        self.db.commit()
        return len(missing)

    def _require_past(self, assignment_id: int) -> None:
        """A 0 for not submitting is allowed only after the due date."""
        if self.clock() <= self.get(assignment_id).due_at:
            raise ValidationError("אפשר לרשום 0 רק אחרי מועד ההגשה")

    def closed_reason(self, assignment: Assignment, student_id: int) -> str:
        """Why the student can't submit now. Empty: they can submit."""
        if assignment.solution_published:
            return "הפתרון פורסם, ולכן ההגשה נסגרה"
        if assignment.grades_published:
            sub = self.submission_of(assignment.id, student_id)
            if (sub and sub.graded) or (sub is None and student_id in self.zeros(assignment.id)):
                return "הציונים כבר פורסמו, אז אי אפשר להגיש את המטלה"
        return ""

    @staticmethod
    def _title(title: str) -> str:
        """The title, trimmed. Required."""
        title = (title or "").strip()
        if not title:
            raise ValidationError("צריך לתת למטלה שם")
        return title

    # ---------- submissions (student) ----------
    def submit(self, assignment_id: int, student: User, file_name: str, upload) -> Submission:
        """One submission per student. Submitting again replaces the file until the lecturer publishes grades.
        After the due date it is allowed, and marked late.

        The student doesn't know if the lecturer already graded before publishing, so submitting again is allowed then too:
        the earlier grading is cleared and the lecturer sees the submission as waiting to be graded again.
        """
        assignment = self.get(assignment_id)
        if not file_name:
            raise ValidationError("בחר קובץ להגשה")
        closed = self.closed_reason(assignment, student.id)
        if closed:
            raise ValidationError(closed)
        previous = self.submission_of(assignment_id, student.id)
        rel = self.files.save_stream(f"submissions/{assignment.id}", file_name, upload)
        if previous:
            self.files.delete(previous.file_path)
            self.db.execute(
                "UPDATE submissions SET file_path = ?, file_name = ?, submitted_at = ?, grade = NULL, feedback = '', "
                "graded_at = 0, ai_grade = NULL, ai_flag = '', ai_at = 0 WHERE id = ?",
                (rel, file_name, self.clock(), previous.id),
            )
        else:
            self.db.execute(
                "INSERT INTO submissions (assignment_id, student_id, file_path, file_name, submitted_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (assignment_id, student.id, rel, file_name, self.clock()),
            )
            self.db.execute("DELETE FROM assignment_zeros WHERE assignment_id = ? AND student_id = ?",
                            (assignment_id, student.id))  # they submitted after all, so the 0 for not submitting is cancelled
        self.db.commit()
        return self.submission_of(assignment_id, student.id)

    def submission_of(self, assignment_id: int, student_id: int) -> Submission | None:
        """The student's submission to the assignment, or None."""
        row = self.db.execute(
            _SUBMISSION_SQL + " WHERE s.assignment_id = ? AND s.student_id = ?", (assignment_id, student_id)
        ).fetchone()
        return Submission.from_row(row) if row else None

    def get_submission(self, submission_id: int) -> Submission:
        """The submission, or NotFound."""
        row = self.db.execute(_SUBMISSION_SQL + " WHERE s.id = ?", (submission_id,)).fetchone()
        if row is None:
            raise NotFound("ההגשה לא נמצאה")
        return Submission.from_row(row)

    def my_submissions(self, course_id: int, student_id: int) -> dict[int, Submission]:
        """For a student's course page: what they already submitted, by assignment."""
        rows = self.db.execute(_SUBMISSION_SQL + " WHERE a.course_id = ? AND s.student_id = ?", (course_id, student_id))
        return {r["assignment_id"]: Submission.from_row(r) for r in rows}

    # ---------- grading (lecturer) ----------
    def roster(self, assignment_id: int) -> list[tuple[User, Submission | None]]:
        """All the course's students, each with their submission (or None), in the order the lecturer needs them."""
        assignment = self.get(assignment_id)
        students = [User.from_row(r) for r in self.db.execute(
            "SELECT u.* FROM users u JOIN enrollments e ON e.user_id = u.id "
            "WHERE e.course_id = ? AND e.role = 'student' ORDER BY u.name", (assignment.course_id,))]
        subs = {r["student_id"]: Submission.from_row(r) for r in self.db.execute(
            _SUBMISSION_SQL + " WHERE s.assignment_id = ?", (assignment_id,))}
        rows = [(u, subs.get(u.id)) for u in students]
        # Open appeals first, then submissions waiting to be graded, then graded ones, and last those who didn't submit
        def order(pair):
            s = pair[1]
            if s is None:
                return 3
            return 0 if s.appeal_status == "pending" else 1 if not s.graded else 2

        rows.sort(key=order)
        return rows

    def counts(self, course_id: int) -> dict[int, dict]:
        """For the lecturer's course page: how many submitted, how many wait to be graded and how many appeals, per assignment."""
        rows = self.db.execute(
            "SELECT a.id, COUNT(s.id) AS submitted, SUM(s.id IS NOT NULL AND s.grade IS NULL) AS ungraded, "
            "SUM(s.appeal_status = 'pending') AS appeals "
            "FROM assignments a LEFT JOIN submissions s ON s.assignment_id = a.id "
            "AND s.student_id IN (SELECT user_id FROM enrollments WHERE course_id = a.course_id AND role = 'student') "
            "WHERE a.course_id = ? GROUP BY a.id", (course_id,))
        return {r["id"]: {"submitted": r["submitted"], "ungraded": r["ungraded"] or 0, "appeals": r["appeals"] or 0}
                for r in rows}

    @staticmethod
    def _parse_grade(grade: str) -> int | None:
        """A whole number from 0 to MAX_GRADE, or None for an empty field."""
        value = (grade or "").strip()
        if not value:
            return None
        try:
            number = int(value)
        except ValueError:
            raise ValidationError("הציון צריך להיות מספר שלם")
        if not 0 <= number <= MAX_GRADE:
            raise ValidationError(f"הציון צריך להיות בין 0 ל-{MAX_GRADE}")
        return number

    def set_grades_published(self, assignment_id: int, published: bool) -> int:
        """Publish the grades to all students at once (or hide them). Returns how many grades became visible."""
        self.get(assignment_id)
        self.db.execute("UPDATE assignments SET grades_published = ? WHERE id = ?", (int(published), assignment_id))
        self.db.commit()
        return self.db.execute(
            "SELECT COUNT(*) FROM submissions WHERE assignment_id = ? AND grade IS NOT NULL", (assignment_id,)
        ).fetchone()[0] + len(self.zeros(assignment_id))

    # ---------- appeals ----------
    def appeal(self, submission_id: int, student: User, text: str) -> Submission:
        """One appeal per submission, only after the grade is published."""
        sub = self.get_submission(submission_id)
        if sub.student_id != student.id:
            raise ValidationError("אפשר לערער רק על הציון שלך")
        if not sub.grade_visible:
            raise ValidationError("אפשר לערער רק אחרי שהציון פורסם")
        if sub.appeal_status:
            raise ValidationError("כבר הגשת ערעור על המטלה הזו")
        text = (text or "").strip()
        if not text:
            raise ValidationError("כתוב על מה אתה מערער ולמה")
        self.db.execute(
            "UPDATE submissions SET appeal_status = 'pending', appeal_text = ?, appeal_at = ? WHERE id = ?",
            (text[:4000], self.clock(), submission_id))
        self.db.commit()
        return self.get_submission(submission_id)

    def resolve_appeal(self, submission_id: int, accept: bool, reply: str, new_grade: str = "") -> Submission:
        """Accepting needs a new grade (the earlier grade is kept for comparison). Rejecting keeps the grade, and the reply is optional."""
        sub = self.get_submission(submission_id)
        if sub.appeal_status != "pending":
            raise ValidationError("אין ערעור פתוח על ההגשה הזו")
        reply = (reply or "").strip()
        if accept:
            number = self._parse_grade(new_grade)
            if number is None:
                raise ValidationError("כדי לקבל את הערעור צריך לכתוב ציון חדש")
            self.db.execute(
                "UPDATE submissions SET appeal_status = 'accepted', appeal_reply = ?, original_grade = grade, "
                "grade = ?, graded_at = ? WHERE id = ?", (reply, number, self.clock(), submission_id))
        else:
            self.db.execute("UPDATE submissions SET appeal_status = 'rejected', appeal_reply = ? WHERE id = ?",
                            (reply, submission_id))
        self.db.commit()
        return self.get_submission(submission_id)

    def grade(self, submission_id: int, grade: str, feedback: str) -> Submission:
        """A grade from 0 to 100 and a comment. An empty grade cancels the grading, and the student can submit again."""
        self.get_submission(submission_id)
        number = self._parse_grade(grade)
        self.db.execute(
            "UPDATE submissions SET grade = ?, feedback = ?, graded_at = ? WHERE id = ?",
            (number, (feedback or "").strip(), self.clock() if number is not None else 0, submission_id),
        )
        self.db.commit()
        return self.get_submission(submission_id)
