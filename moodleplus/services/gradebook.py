"""The course's grades: exams and quizzes, a weight for each grade, and the weighted grade.

A student sees only published grades, and their weighted grade is computed only from those ("so far").
A missing grade doesn't count. Someone who should get 0 gets it from the lecturer explicitly.
"""
from __future__ import annotations

import csv
import io
import sqlite3
import time
from dataclasses import dataclass
from datetime import date
from typing import Callable

from ..errors import NotFound, ValidationError
from ..models import Course, User
from .assignments import HEBREW_MONTHS
from .users import StudentImporter, UserService

KINDS = {"exam": "מבחן", "quiz": "בוחן", "assignment": "מטלה"}
GRADE_KEYS = ("grade", "score", "mark", "ציון", "ציון סופי")
TOTAL_WEIGHT = 100
WHOLE = 99.9     # from here the grade is complete: three equal parts are often written as 33.3 each
PASS_GRADE = 60  # below this the grade shows in red


def parse_grade(value) -> float | None:
    """'87', '87.5' or '87,5' -> a number from 0 to 100. Empty -> None."""
    text = str(value if value is not None else "").strip().replace(",", ".")
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        raise ValidationError(f"״{text}״ הוא לא ציון. כתוב מספר בין 0 ל-100")
    if not 0 <= number <= 100:  # nan fails here too
        raise ValidationError(f"הציון {text} לא בין 0 ל-100")
    return round(number, 2)


def parse_weight(value) -> float:
    """A weight in percent (0 to 100). Empty -> 0."""
    try:
        return parse_grade(value) or 0.0
    except ValidationError:
        raise ValidationError(f"המשקל ״{value}״ צריך להיות מספר בין 0 ל-100")


def fmt_grade(value: float | None) -> str:
    """87.0 -> '87', 87.5 -> '87.5', None -> '–'."""
    return "–" if value is None else f"{round(value, 2):g}"


def tone(grade: float) -> str:
    """The colour of a grade: 'danger' (red) below 60. A passing grade has no colour, so the red ones stand out."""
    return "danger" if grade < PASS_GRADE else "plain"


@dataclass(frozen=True)
class Exam:
    """An exam or quiz of a course."""

    id: int
    course_id: int
    title: str
    kind: str       # exam | quiz
    held_on: str    # 'YYYY-MM-DD' or empty
    weight: float
    published: bool

    @property
    def kind_label(self) -> str:
        return KINDS[self.kind]

    @property
    def date_label(self) -> str:
        """The date in Hebrew, e.g. '20 בנובמבר 2026' (empty if there is no date)."""
        if not self.held_on:
            return ""
        d = date.fromisoformat(self.held_on)
        return f"{d.day} ב{HEBREW_MONTHS[d.month - 1]} {d.year}"

    @classmethod
    def from_row(cls, r) -> "Exam":
        return cls(r["id"], r["course_id"], r["title"], r["kind"], r["held_on"], r["weight"], bool(r["published"]))


@dataclass(frozen=True)
class ExamGrade:
    """A student's grade in an exam, with the appeal."""

    id: int
    exam_id: int
    student_id: int
    student_name: str
    grade: float
    published: bool
    appeal_status: str       # '' | pending | accepted | rejected
    appeal_text: str
    appeal_reply: str
    original_grade: float | None

    @property
    def can_appeal(self) -> bool:
        """The grade is published and there is no appeal yet."""
        return self.published and not self.appeal_status

    @classmethod
    def from_row(cls, r) -> "ExamGrade":
        return cls(r["id"], r["exam_id"], r["student_id"], r["student_name"], r["grade"], bool(r["published"]),
                   r["appeal_status"], r["appeal_text"], r["appeal_reply"], r["original_grade"])


@dataclass(frozen=True)
class ImportReport:
    """What a grade import did."""

    updated: int
    unknown: int   # emails that don't belong to a student in the course
    invalid: int   # rows with no email or with a bad grade


_GRADE_SQL = (
    "SELECT g.*, u.name AS student_name, e.published FROM exam_grades g "
    "JOIN exams e ON e.id = g.exam_id JOIN users u ON u.id = g.student_id "
    "JOIN enrollments n ON n.user_id = g.student_id AND n.course_id = e.course_id AND n.role = 'student'"
)


class ExamService:
    """Exams and quizzes: setup, entering grades (by hand or from a file), publishing and appeals."""

    def __init__(self, db: sqlite3.Connection, clock: Callable[[], float] = time.time):
        self.db = db
        self.clock = clock

    # ---------- exams ----------
    def list(self, course_id: int) -> list[Exam]:
        """The course's exams by date (exams with no date last)."""
        rows = self.db.execute(
            "SELECT * FROM exams WHERE course_id = ? ORDER BY held_on = '', held_on, id", (course_id,))
        return [Exam.from_row(r) for r in rows]

    def get(self, exam_id: int) -> Exam:
        """The exam, or NotFound."""
        row = self.db.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
        if row is None:
            raise NotFound("המבחן לא נמצא")
        return Exam.from_row(row)

    def create(self, course_id: int, title: str, kind: str, held_on: str = "", weight="") -> Exam:
        """Add an exam. Its weight can't push the course's total weight over 100%."""
        title, kind, held_on = self._clean(title, kind, held_on)
        number = parse_weight(weight)
        left = TOTAL_WEIGHT - Gradebook(self.db).total_weight(course_id)
        if number > left + 1e-9:
            raise ValidationError(f"נשארו {fmt_grade(max(left, 0))}% לחלק. אפשר לשנות משקלים בטבלת הציונים")
        cur = self.db.execute("INSERT INTO exams (course_id, title, kind, held_on, weight) VALUES (?, ?, ?, ?, ?)",
                              (course_id, title, kind, held_on, number))
        self.db.commit()
        return self.get(cur.lastrowid)

    def update(self, exam_id: int, title: str, kind: str, held_on: str = "") -> Exam:
        """Change the exam's title, kind and date (the weight is changed in the grade table)."""
        self.get(exam_id)
        self.db.execute("UPDATE exams SET title = ?, kind = ?, held_on = ? WHERE id = ?",
                        (*self._clean(title, kind, held_on), exam_id))
        self.db.commit()
        return self.get(exam_id)

    def delete(self, exam_id: int) -> None:
        """Delete the exam and its grades."""
        self.get(exam_id)
        self.db.execute("DELETE FROM exams WHERE id = ?", (exam_id,))
        self.db.commit()

    def set_published(self, exam_id: int, published: bool) -> int:
        """Publish the grades to everyone at once (or hide them). Returns how many students see a grade."""
        self.get(exam_id)
        self.db.execute("UPDATE exams SET published = ? WHERE id = ?", (int(published), exam_id))
        self.db.commit()
        return len(self.grades(exam_id))

    @staticmethod
    def _clean(title: str, kind: str, held_on: str) -> tuple[str, str, str]:
        """Check and tidy the title, the kind (exam or quiz) and the date."""
        title = (title or "").strip()[:200]
        if not title:
            raise ValidationError("צריך לתת שם למבחן")
        if kind not in ("exam", "quiz"):
            raise ValidationError("בחר אם זה מבחן או בוחן")
        held_on = (held_on or "").strip()
        if held_on:
            try:
                held_on = date.fromisoformat(held_on).isoformat()
            except ValueError:
                raise ValidationError("התאריך לא תקין")
        return title, kind, held_on

    # ---------- grades ----------
    def grades(self, exam_id: int) -> dict[int, ExamGrade]:
        """The exam's grades, by student id."""
        return {r["student_id"]: ExamGrade.from_row(r)
                for r in self.db.execute(_GRADE_SQL + " WHERE g.exam_id = ?", (exam_id,))}

    def get_grade(self, grade_id: int) -> ExamGrade:
        """The grade, or NotFound."""
        row = self.db.execute(_GRADE_SQL + " WHERE g.id = ?", (grade_id,)).fetchone()
        if row is None:
            raise NotFound("הציון לא נמצא")
        return ExamGrade.from_row(row)

    def roster(self, exam_id: int) -> list[tuple[User, ExamGrade | None]]:
        """All the course's students, each with their grade (or None)."""
        grades = self.grades(exam_id)
        return [(u, grades.get(u.id)) for u in Gradebook(self.db).students(self.get(exam_id).course_id)]

    def save_grades(self, exam_id: int, changes: dict[int, str]) -> int:
        """Save only what changed. Everything is checked first, so one error doesn't save half the class.
        An empty value deletes the grade.
        """
        exam = self.get(exam_id)
        enrolled = {u.id: u for u in Gradebook(self.db).students(exam.course_id)}
        parsed: dict[int, float | None] = {}
        for student_id, value in changes.items():
            if student_id not in enrolled:
                raise ValidationError("אפשר לתת ציון רק לסטודנטים של הקורס")
            try:
                parsed[student_id] = parse_grade(value)
            except ValidationError as err:
                raise ValidationError(f"{enrolled[student_id].name}: {err.message}")
        for student_id, number in parsed.items():
            if number is None:
                self.db.execute("DELETE FROM exam_grades WHERE exam_id = ? AND student_id = ?", (exam_id, student_id))
            else:
                self.db.execute(
                    "INSERT INTO exam_grades (exam_id, student_id, grade) VALUES (?, ?, ?) "
                    "ON CONFLICT (exam_id, student_id) DO UPDATE SET grade = excluded.grade",
                    (exam_id, student_id, number))
        self.db.commit()
        return len(parsed)

    def import_file(self, exam_id: int, filename: str, data: bytes) -> ImportReport:
        """A CSV or XLSX with an email column and a grade column (Moodle's "Grade/100.00" works too)."""
        exam = self.get(exam_id)
        reader = StudentImporter(UserService(self.db))
        try:
            rows = reader.read_rows(filename, data)
        except ValidationError:
            raise
        except Exception:  # a broken file, or another file whose extension was changed
            raise ValidationError("לא הצלחתי לקרוא את הקובץ. שמור אותו מחדש כ-CSV או XLSX")
        key = self._grade_column(rows)
        by_email = {u.email.lower(): u.id for u in Gradebook(self.db).students(exam.course_id)}
        changes: dict[int, str] = {}
        unknown = invalid = 0
        for row in rows:
            _, email = reader._extract(row)
            value = row.get(key)
            if value is None or not str(value).strip() or str(value).strip() == "-":
                continue  # empty (or Moodle's "-"): no grade, leave what was already saved
            if not email:
                invalid += 1
                continue
            if email not in by_email:
                unknown += 1
                continue
            try:
                changes[by_email[email]] = fmt_grade(parse_grade(value))
            except ValidationError:
                invalid += 1
        return ImportReport(self.save_grades(exam_id, changes), unknown, invalid)

    @staticmethod
    def _grade_column(rows: list[dict]) -> str:
        """The name of the grade column: one of GRADE_KEYS, or Moodle's "Grade/100.00" style."""
        key = next((k for k in (rows[0] if rows else {})
                    if k in GRADE_KEYS or k.startswith(("grade/", "grade (", "ציון/", "ציון ("))), None)
        if key is None:
            raise ValidationError("לא מצאתי בקובץ עמודת ציון. קרא לעמודה ״ציון״ או grade")
        return key

    def counts(self, course_id: int) -> dict[int, dict]:
        """For the lecturer's course page: how many grades were entered and how many appeals are open, per exam."""
        result = {e.id: {"graded": 0, "appeals": 0} for e in self.list(course_id)}
        for r in self.db.execute(_GRADE_SQL + " WHERE e.course_id = ?", (course_id,)):
            result[r["exam_id"]]["graded"] += 1
            result[r["exam_id"]]["appeals"] += r["appeal_status"] == "pending"
        return result

    # ---------- appeals ----------
    def pending_appeals(self, exam_id: int) -> list[ExamGrade]:
        """The exam's open appeals, oldest first."""
        rows = self.db.execute(_GRADE_SQL + " WHERE g.exam_id = ? AND g.appeal_status = 'pending' ORDER BY g.appeal_at",
                               (exam_id,))
        return [ExamGrade.from_row(r) for r in rows]

    def appeal(self, grade_id: int, student: User, text: str) -> ExamGrade:
        """One appeal per grade, only after the grade is published."""
        g = self.get_grade(grade_id)
        if g.student_id != student.id:
            raise ValidationError("אפשר לערער רק על הציון שלך")
        if not g.published:
            raise ValidationError("אפשר לערער רק אחרי שהציון פורסם")
        if g.appeal_status:
            raise ValidationError("כבר הגשת ערעור על הציון הזה")
        text = (text or "").strip()
        if not text:
            raise ValidationError("כתוב על מה אתה מערער ולמה")
        self.db.execute("UPDATE exam_grades SET appeal_status = 'pending', appeal_text = ?, appeal_at = ? WHERE id = ?",
                        (text[:4000], self.clock(), grade_id))
        self.db.commit()
        return self.get_grade(grade_id)

    def resolve_appeal(self, grade_id: int, accept: bool, reply: str, new_grade: str = "") -> ExamGrade:
        """Accepting needs a new grade (the earlier one is kept for comparison). Rejecting keeps the grade. The reply is optional."""
        g = self.get_grade(grade_id)
        if g.appeal_status != "pending":
            raise ValidationError("אין ערעור פתוח על הציון הזה")
        reply = (reply or "").strip()[:2000]
        if accept:
            number = parse_grade(new_grade)
            if number is None:
                raise ValidationError("כדי לקבל את הערעור צריך לכתוב ציון חדש")
            self.db.execute("UPDATE exam_grades SET appeal_status = 'accepted', appeal_reply = ?, "
                            "original_grade = grade, grade = ? WHERE id = ?", (reply, number, grade_id))
        else:
            self.db.execute("UPDATE exam_grades SET appeal_status = 'rejected', appeal_reply = ? WHERE id = ?",
                            (reply, grade_id))
        self.db.commit()
        return self.get_grade(grade_id)


# ---------- the whole course ----------
@dataclass(frozen=True)
class Component:
    """One part of the final grade: an assignment, an exam or a quiz."""
    key: str        # 'a12' for an assignment, 'e3' for an exam or quiz
    id: int
    kind: str       # assignment | exam | quiz
    title: str
    weight: float
    published: bool

    @property
    def kind_label(self) -> str:
        return KINDS[self.kind]


@dataclass(frozen=True)
class Cell:
    """One component's grade for one student (None = no grade yet)."""

    component: Component
    grade: float | None
    exam_grade: ExamGrade | None = None


@dataclass(frozen=True)
class GradeRow:
    """A student's grades in all components."""

    student: User | None
    cells: list[Cell]

    @property
    def covered(self) -> float:
        """How many percent of the final grade already have a grade."""
        return sum(c.component.weight for c in self.cells if c.grade is not None)

    @property
    def weighted(self) -> float | None:
        """The weighted average of the grades so far, scaled to what is covered. None if nothing is graded yet.
        Example: 90 in a 30% component and nothing else -> 90.
        """
        if not self.covered:
            return None
        total = sum(c.component.weight * c.grade for c in self.cells if c.grade is not None)
        return round(total / self.covered, 1)

    @property
    def final(self) -> float | None:
        """The final grade of the course, or None as long as a part of it has no grade yet."""
        return self.weighted if round(self.covered, 2) >= WHOLE else None


@dataclass(frozen=True)
class Average:
    """A student's average over the courses that already have a final grade."""

    finals: dict[int, float]  # course id -> the final grade
    value: float
    by_credits: bool


class Gradebook:
    """The course's grades as a whole: the components, their weights, the lecturer's table and a student's own view."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def students(self, course_id: int) -> list[User]:
        """The course's students by name."""
        return [User.from_row(r) for r in self.db.execute(
            "SELECT u.* FROM users u JOIN enrollments e ON e.user_id = u.id "
            "WHERE e.course_id = ? AND e.role = 'student' ORDER BY u.name", (course_id,))]

    def components(self, course_id: int) -> list[Component]:
        """All the course's graded items: assignments (by due date), then exams."""
        result = [Component(f"a{r['id']}", r["id"], "assignment", r["title"], r["weight"], bool(r["grades_published"]))
                  for r in self.db.execute("SELECT * FROM assignments WHERE course_id = ? ORDER BY due_at, id",
                                           (course_id,))]
        result += [Component(f"e{e.id}", e.id, e.kind, e.title, e.weight, e.published)
                   for e in ExamService(self.db).list(course_id)]
        return result

    def total_weight(self, course_id: int) -> float:
        """The sum of all the components' weights."""
        return sum(c.weight for c in self.components(course_id))

    def set_weights(self, course_id: int, weights: dict[str, str]) -> float:
        """A weight for each component in percent, up to 100 together. A component not sent stays as it was."""
        components = self.components(course_id)
        new = {c.key: parse_weight(weights[c.key]) if c.key in weights else c.weight for c in components}
        total = sum(new.values())
        if total > TOTAL_WEIGHT + 1e-9:
            raise ValidationError(f"המשקלים מגיעים ל-{fmt_grade(total)}%. אפשר לחלק עד 100%")
        for c in components:
            table = "assignments" if c.kind == "assignment" else "exams"
            self.db.execute(f"UPDATE {table} SET weight = ? WHERE id = ?", (new[c.key], c.id))
        self.db.commit()
        return total

    def _assignment_grades(self, course_id: int) -> dict[tuple[int, int], float]:
        """(assignment, student) -> grade, including a 0 the lecturer gave for not submitting."""
        grades = {(r[0], r[1]): 0.0 for r in self.db.execute(
            "SELECT z.assignment_id, z.student_id FROM assignment_zeros z "
            "JOIN assignments a ON a.id = z.assignment_id WHERE a.course_id = ?", (course_id,))}
        grades.update({(r[0], r[1]): float(r[2]) for r in self.db.execute(
            "SELECT s.assignment_id, s.student_id, s.grade FROM submissions s "
            "JOIN assignments a ON a.id = s.assignment_id WHERE a.course_id = ? AND s.grade IS NOT NULL",
            (course_id,))})
        return grades

    def for_student(self, course_id: int, student_id: int) -> GradeRow:
        """What the student sees: only published grades. An unpublished grade isn't in the weighted grade either."""
        assignments = self._assignment_grades(course_id)
        exams = {r["exam_id"]: ExamGrade.from_row(r) for r in self.db.execute(
            _GRADE_SQL + " WHERE e.course_id = ? AND g.student_id = ? AND e.published = 1", (course_id, student_id))}
        cells = []
        for c in self.components(course_id):
            if c.kind == "assignment":
                cells.append(Cell(c, assignments.get((c.id, student_id)) if c.published else None))
            else:
                g = exams.get(c.id)
                cells.append(Cell(c, g.grade if g else None, g))
        return GradeRow(None, cells)

    def average(self, student: User, courses: list[Course]) -> Average | None:
        """The average of the student's final grades. A course starts to count only when its final grade is complete,
        and until the first one there is no average. Courses count by their credits, and if the credits of one of them
        aren't known, they all count the same.
        """
        finals = {c.id: self.for_student(c.id, student.id).final for c in courses}
        finals = {course_id: grade for course_id, grade in finals.items() if grade is not None}
        if not finals:
            return None
        credits = {c.id: c.credits for c in courses if c.id in finals}
        by_credits = all(credits.values())
        weights = credits if by_credits else dict.fromkeys(finals, 1)
        total = sum(grade * weights[course_id] for course_id, grade in finals.items())
        return Average(finals, round(total / sum(weights.values()), 1), by_credits)

    def table(self, course_id: int) -> tuple[list[Component], list[GradeRow]]:
        """For the lecturer: all students against all components, including grades not published yet."""
        components = self.components(course_id)
        grades: dict[tuple[str, int], float] = {
            (f"a{a}", s): g for (a, s), g in self._assignment_grades(course_id).items()}
        grades.update({(f"e{r['exam_id']}", r["student_id"]): r["grade"]
                       for r in self.db.execute(_GRADE_SQL + " WHERE e.course_id = ?", (course_id,))})
        rows = [GradeRow(u, [Cell(c, grades.get((c.key, u.id))) for c in components])
                for u in self.students(course_id)]
        return components, rows

    def to_csv(self, course_id: int) -> bytes:
        """The grade table as a CSV that opens in Excel."""
        components, rows = self.table(course_id)
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["שם", "מייל"] + [f"{c.title} ({fmt_grade(c.weight)}%)" for c in components]
                   + ["ציון משוקלל", "אחוז מהציון הסופי"])
        for row in rows:
            w.writerow([row.student.name, row.student.email]
                       + ["" if c.grade is None else fmt_grade(c.grade) for c in row.cells]
                       + ["" if row.weighted is None else fmt_grade(row.weighted), f"{fmt_grade(row.covered)}%"])
        return out.getvalue().encode("utf-8-sig")
