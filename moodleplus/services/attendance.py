"""Attendance lessons, samples, student check-ins and the report.

A check-in is based only on the sound code: the lecturer's computer plays a code that changes every few seconds,
and the student's phone decodes it and sends it to the server. No valid code, no check-in, but the lecturer
can mark a student by hand in the lesson report.
"""
import io
import sqlite3
from dataclasses import dataclass

from ..errors import NotFound, ServiceError, ValidationError
from ..models import User
from .spreadsheet import SafeCsvWriter
from .tokens import AudioTokenService, TokenClock

MAX_SAMPLES = 5
# After this many wrong codes the student is locked out of the sample.
# The chance of guessing: 5 tries x 2 valid codes out of 4096, about a quarter of a percent
MAX_WRONG_CODES = 5

METHOD_LABELS = {"audio": "נוכח", "manual": "נוכח (סימון ידני)"}


class SampleLimitReached(ServiceError):
    """The lesson already has MAX_SAMPLES samples."""

    status = 409


class SampleClosed(ServiceError):
    """The sample is closed."""

    status = 410


class AlreadyCheckedIn(ServiceError):
    """The student is already marked present in this sample."""

    status = 409


class WrongCode(ServiceError):
    """The code doesn't match the sound in the room (wrong, or too old)."""

    status = 422


class TooManyAttempts(ServiceError):
    """Too many wrong codes in this sample."""

    status = 429


@dataclass(frozen=True)
class Lesson:
    """A lesson of a course, by number. It is created when its first sample opens."""

    id: int
    course_id: int
    number: int


@dataclass(frozen=True)
class Sample:
    """One attendance check in a lesson (up to 5 per lesson), open between opened_at and closes_at."""

    id: int
    lesson_id: int
    seq: int
    opened_at: float
    closes_at: float
    course_id: int
    lesson_number: int

    def is_open(self, at: float) -> bool:
        """Is the sample open at time `at`?"""
        return self.opened_at <= at < self.closes_at

    def seconds_left(self, at: float) -> int:
        """Whole seconds until it closes (0 once closed)."""
        return max(0, int(round(self.closes_at - at)))


@dataclass(frozen=True)
class Record:
    """A student marked present in a sample: by sound ("audio") or by the lecturer ("manual")."""

    id: int
    sample_id: int
    student_id: int
    at: float
    method: str
    marked_by: int | None = None

    @property
    def manual(self) -> bool:
        return self.method == "manual"

    @property
    def label(self) -> str:
        """The mark as shown in the report and the CSV."""
        return METHOD_LABELS.get(self.method, self.method)

    @classmethod
    def from_row(cls, r) -> "Record":
        return cls(r["id"], r["sample_id"], r["student_id"], r["at"], r["method"], r["marked_by"])


@dataclass(frozen=True)
class Attendee:
    """A row in the live list on the sample screen."""
    student_id: int
    name: str
    at: float
    method: str


class AttendanceService:
    """Opening and closing samples, checking students in, and manual marks."""

    def __init__(self, db: sqlite3.Connection, audio: AudioTokenService, clock: TokenClock):
        self.db = db
        self.audio = audio
        self.clock = clock

    # ---------- lessons & samples ----------
    def lessons(self, course_id: int) -> list[Lesson]:
        """The course's lessons, newest first."""
        rows = self.db.execute(
            "SELECT id, course_id, number FROM lessons WHERE course_id = ? ORDER BY number DESC", (course_id,)
        )
        return [Lesson(r["id"], r["course_id"], r["number"]) for r in rows]

    def get_lesson(self, lesson_id: int) -> Lesson:
        """The lesson, or NotFound."""
        r = self.db.execute("SELECT id, course_id, number FROM lessons WHERE id = ?", (lesson_id,)).fetchone()
        if r is None:
            raise NotFound("השיעור לא נמצא")
        return Lesson(r["id"], r["course_id"], r["number"])

    def _lesson_for(self, course_id: int, number: int) -> int:
        """The id of the lesson with this number, created if it doesn't exist yet."""
        self.db.execute("INSERT OR IGNORE INTO lessons (course_id, number) VALUES (?, ?)", (course_id, number))
        return self.db.execute(
            "SELECT id FROM lessons WHERE course_id = ? AND number = ?", (course_id, number)
        ).fetchone()["id"]

    _SAMPLE_SQL = (
        "SELECT s.*, l.course_id, l.number AS lesson_number FROM attendance_samples s "
        "JOIN lessons l ON l.id = s.lesson_id "
    )

    @staticmethod
    def _sample(r) -> Sample:
        """A Sample from a row of _SAMPLE_SQL."""
        return Sample(r["id"], r["lesson_id"], r["seq"], r["opened_at"], r["closes_at"], r["course_id"], r["lesson_number"])

    def get_sample(self, sample_id: int) -> Sample:
        """The sample, or NotFound."""
        r = self.db.execute(self._SAMPLE_SQL + "WHERE s.id = ?", (sample_id,)).fetchone()
        if r is None:
            raise NotFound("הדגימה לא נמצאה")
        return self._sample(r)

    def samples(self, lesson_id: int) -> list[Sample]:
        """The lesson's samples in order."""
        rows = self.db.execute(self._SAMPLE_SQL + "WHERE s.lesson_id = ? ORDER BY s.seq", (lesson_id,))
        return [self._sample(r) for r in rows]

    def open_sample_for(self, course_id: int) -> Sample | None:
        """The course's currently open sample, or None."""
        now = self.clock.now()
        r = self.db.execute(
            self._SAMPLE_SQL + "WHERE l.course_id = ? AND s.opened_at <= ? AND s.closes_at > ? "
            "ORDER BY s.opened_at DESC LIMIT 1",
            (course_id, now, now),
        ).fetchone()
        return self._sample(r) if r else None

    def open_sample(self, course_id: int, lesson_number: int, duration_seconds: int, opened_by: User) -> Sample:
        """Open a sample. If there is no lesson with this number yet, it is created now.
        Only one open sample per course, and up to MAX_SAMPLES per lesson.
        """
        if lesson_number < 1:
            raise ValidationError("מספר השיעור צריך להיות 1 ומעלה")
        if not 15 <= duration_seconds <= 15 * 60:
            raise ValidationError("משך הדגימה צריך להיות בין 15 שניות ל-15 דקות")
        if self.open_sample_for(course_id):
            raise ValidationError("כבר יש דגימה פתוחה בקורס. סגור אותה לפני שפותחים חדשה")

        lesson_id = self._lesson_for(course_id, lesson_number)
        count = self.db.execute(
            "SELECT COUNT(*) FROM attendance_samples WHERE lesson_id = ?", (lesson_id,)
        ).fetchone()[0]
        if count >= MAX_SAMPLES:
            self.db.rollback()
            raise SampleLimitReached(f"בשיעור {lesson_number} כבר יש {MAX_SAMPLES} דגימות. אי אפשר לפתוח עוד")
        now = self.clock.now()
        try:
            cur = self.db.execute(
                "INSERT INTO attendance_samples (lesson_id, seq, opened_at, closes_at, opened_by) VALUES (?, ?, ?, ?, ?)",
                (lesson_id, count + 1, now, now + duration_seconds, opened_by.id),
            )
        except sqlite3.IntegrityError:  # two opens at the same moment. The UNIQUE and the CHECK protect us
            self.db.rollback()
            raise SampleLimitReached("הדגימה כבר נפתחה. רענן את העמוד")
        self.db.commit()
        return self.get_sample(cur.lastrowid)

    def close_sample(self, sample_id: int) -> None:
        """Close the sample now (if it is still open) by moving its closing time to now."""
        sample = self.get_sample(sample_id)
        now = self.clock.now()
        if sample.closes_at > now:
            self.db.execute("UPDATE attendance_samples SET closes_at = ? WHERE id = ?", (now, sample_id))
            self.db.commit()

    def count(self, sample_id: int) -> int:
        """How many students are marked in the sample."""
        return self.db.execute(
            "SELECT COUNT(*) FROM attendance_records WHERE sample_id = ?", (sample_id,)
        ).fetchone()[0]

    def attendees(self, sample_id: int) -> list[Attendee]:
        """Who has checked in to the sample, last to first."""
        rows = self.db.execute(
            "SELECT r.student_id, u.name, r.at, r.method FROM attendance_records r "
            "JOIN users u ON u.id = r.student_id WHERE r.sample_id = ? ORDER BY r.at DESC, r.id DESC",
            (sample_id,),
        )
        return [Attendee(r["student_id"], r["name"], r["at"], r["method"]) for r in rows]

    # ---------- student check-in ----------
    def _accepting(self, sample: Sample, at: float) -> bool:
        """The sample is open, or closed just now: a code caught before closing may still be on its way from the phone."""
        return sample.opened_at <= at < sample.closes_at + self.clock.window_seconds

    def wrong_attempts(self, sample_id: int, student_id: int) -> int:
        """How many wrong codes the student sent in this sample."""
        r = self.db.execute(
            "SELECT wrong FROM attendance_attempts WHERE sample_id = ? AND student_id = ?", (sample_id, student_id)
        ).fetchone()
        return r["wrong"] if r else 0

    def attempts_left(self, sample_id: int, student_id: int) -> int:
        """How many more wrong codes the student may send before being locked out."""
        return max(0, MAX_WRONG_CODES - self.wrong_attempts(sample_id, student_id))

    def check_in(self, sample_id: int, student: User, audio_code) -> Record:
        """Check in with the code the phone decoded. An old code (a recording, a call with a delay) or a wrong one isn't accepted.

        Steps:
            sample not accepting codes       -> SampleClosed
            student already marked           -> AlreadyCheckedIn
            no attempts left                 -> TooManyAttempts
            code doesn't verify              -> count a wrong attempt, WrongCode
            otherwise                        -> save an "audio" record
        """
        sample = self.get_sample(sample_id)
        now = self.clock.now()
        if not self._accepting(sample, now):
            raise SampleClosed("הדגימה כבר נסגרה")
        if self.record_for(sample_id, student.id):
            raise AlreadyCheckedIn("כבר נרשמת לדגימה הזו")
        if self.attempts_left(sample_id, student.id) == 0:
            raise TooManyAttempts("היו יותר מדי ניסיונות עם קוד שגוי. פנה למרצה כדי שיסמן אותך")

        if not self.audio.verify(sample_id, audio_code, now):
            self.db.execute(
                "INSERT INTO attendance_attempts (sample_id, student_id, wrong) VALUES (?, ?, 1) "
                "ON CONFLICT (sample_id, student_id) DO UPDATE SET wrong = wrong + 1",
                (sample_id, student.id),
            )
            self.db.commit()
            left = self.attempts_left(sample_id, student.id)
            raise WrongCode("הקוד שנקלט לא תאם את הצליל בכיתה. התקרב לרמקול ונסה שוב"
                            + (f" (נשארו {left} ניסיונות)" if left else ""))
        return self._insert(sample_id, student.id, now, "audio", None, AlreadyCheckedIn("כבר נרשמת לדגימה הזו"))

    def _insert(self, sample_id: int, student_id: int, at: float, method: str, marked_by: int | None,
                duplicate: ServiceError) -> Record:
        """Insert a record. If the student is already marked (two requests at once), raise `duplicate`."""
        try:
            cur = self.db.execute(
                "INSERT INTO attendance_records (sample_id, student_id, at, method, marked_by) VALUES (?, ?, ?, ?, ?)",
                (sample_id, student_id, at, method, marked_by),
            )
        except sqlite3.IntegrityError:  # two requests at the same moment. The UNIQUE protects us
            self.db.rollback()
            raise duplicate
        self.db.commit()
        return self.get_record(cur.lastrowid)

    # ---------- lecturer corrections ----------
    def mark_manual(self, sample_id: int, student_id: int, by: User) -> Record:
        """The lecturer marks a student whose phone didn't pick up the sound. Works on closed samples too."""
        self.get_sample(sample_id)
        return self._insert(sample_id, student_id, self.clock.now(), "manual", by.id,
                            AlreadyCheckedIn("הסטודנט כבר מסומן כנוכח בדגימה הזו"))

    def remove_record(self, record_id: int) -> None:
        """Cancel a mark (sound or manual)."""
        self.get_record(record_id)
        self.db.execute("DELETE FROM attendance_records WHERE id = ?", (record_id,))
        self.db.commit()

    # ---------- queries ----------
    def get_record(self, record_id: int) -> Record:
        """The record, or NotFound."""
        r = self.db.execute("SELECT * FROM attendance_records WHERE id = ?", (record_id,)).fetchone()
        if r is None:
            raise NotFound("הרשומה לא נמצאה")
        return Record.from_row(r)

    def record_for(self, sample_id: int, student_id: int) -> Record | None:
        """The student's record in the sample, or None."""
        r = self.db.execute(
            "SELECT * FROM attendance_records WHERE sample_id = ? AND student_id = ?", (sample_id, student_id)
        ).fetchone()
        return Record.from_row(r) if r else None

    def records(self, lesson_id: int) -> list[Record]:
        """All records of a lesson's samples."""
        rows = self.db.execute(
            "SELECT r.* FROM attendance_records r JOIN attendance_samples s ON s.id = r.sample_id "
            "WHERE s.lesson_id = ?",
            (lesson_id,),
        )
        return [Record.from_row(r) for r in rows]


@dataclass
class ReportRow:
    """A student's row in the report: a cell per sample (the record, or None if absent), and the percent present."""

    student: User
    cells: list[Record | None]
    percent: int


class AttendanceReport:
    """A table of students against the samples of one lesson, with the attendance percent."""

    def __init__(self, attendance: AttendanceService):
        self.attendance = attendance

    def build(self, lesson_id: int, students: list[User]) -> tuple[list[Sample], list[ReportRow]]:
        """The lesson's samples, and a row per student."""
        samples = self.attendance.samples(lesson_id)
        by_key = {(r.sample_id, r.student_id): r for r in self.attendance.records(lesson_id)}
        rows = []
        for st in students:
            cells = [by_key.get((s.id, st.id)) for s in samples]
            present = sum(1 for c in cells if c)
            percent = round(100 * present / len(samples)) if samples else 0
            rows.append(ReportRow(st, cells, percent))
        return samples, rows

    def to_csv(self, lesson: Lesson, students: list[User]) -> bytes:
        """The report as a CSV. utf-8-sig (with a BOM) so Excel shows the Hebrew correctly."""
        samples, rows = self.build(lesson.id, students)
        out = io.StringIO()
        w = SafeCsvWriter(out)
        w.writerow(["שם", "מייל"] + [f"דגימה {s.seq}" for s in samples] + ["אחוז נוכחות"])
        for row in rows:
            w.writerow(
                [row.student.name, row.student.email]
                + [c.label if c else "חסר" for c in row.cells]
                + [f"{row.percent}%"]
            )
        return out.getvalue().encode("utf-8-sig")
