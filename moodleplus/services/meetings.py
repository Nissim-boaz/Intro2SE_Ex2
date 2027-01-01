"""The hours themselves: the fixed hours of the courses, and the events that users add for themselves. The calendar that is
built from them is in timetable.py.

What a user adds, nobody else sees. A user can also hide hours that aren't theirs: a course often has several practice
groups, and a student goes to one of them.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, replace
from datetime import date, timedelta

from ..errors import Forbidden, NotFound, ValidationError
from ..models import User
from .assignments import HEBREW_MONTHS
from .courses import EnrollmentService

DAYS = ("ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת")  # a week starts on Sunday
KINDS = {"lecture": "הרצאה", "practice": "תרגול", "lab": "מעבדה", "office": "שעת קבלה"}
REPEATS = {"none": "אף פעם", "day": "כל יום", "week": "כל שבוע", "2weeks": "כל שבועיים", "month": "כל חודש", "year": "כל שנה"}
ONE_DAY = timedelta(days=1)
FAR = timedelta(days=366 * 9)  # the longest wait is for the 29th of February, sometimes 8 years


@dataclass(frozen=True)
class Meeting:
    """Hours in the calendar: of a course, always every week, or an event of one user."""

    id: int
    course_id: int | None  # None: a user added it
    user_id: int | None    # None: it belongs to a course
    title: str             # the course's name, or what the user wrote
    kind: str              # a key of KINDS. Empty in what a user added
    weekday: int           # 0 is Sunday
    starts: str            # '10:00'. Empty, like `ends`, in something of whole days
    ends: str
    place: str
    first_on: str = ""     # '2026-11-30'. Only in what a user added: the day it is on, or the first one.
    last_on: str = ""      # The last day, of whole days or of a repetition. Empty is a repetition without an end
    uid: str = ""          # the event's id in the calendar that it came from
    repeat: str = "week"   # a key of REPEATS
    notes: str = ""        # only in what a user added

    @property
    def is_own(self) -> bool:
        return self.course_id is None

    @property
    def all_day(self) -> bool:
        return not self.starts

    @property
    def key(self) -> str:
        return f"meeting-{self.id}"

    @property
    def calendar(self) -> str:
        """Which of the user's calendars it is in. See CalendarSettings."""
        return f"course-{self.course_id}" if self.course_id else "imported" if self.uid else "mine"

    # ---------- when ----------
    def is_on(self, day: date) -> bool:
        text = day.isoformat()
        if (self.first_on and text < self.first_on) or (self.last_on and text > self.last_on):
            return False
        if self.repeat == "week":
            return self.weekday == weekday_of(day)
        if self.repeat in ("none", "day"):
            return True
        first = date.fromisoformat(self.first_on)
        if self.repeat == "2weeks":
            return (day - first).days % 14 == 0
        # Like in other calendars, a month without this day is skipped
        return day.day == first.day and (self.repeat == "month" or day.month == first.month)

    def next_on(self, day: date) -> date | None:
        """The first day that it is on, from this day on. None when it is over."""
        day = max(day, date.fromisoformat(self.first_on)) if self.first_on else day
        last = date.fromisoformat(self.last_on) if self.last_on else day + FAR
        while day <= last:
            if self.is_on(day):
                return day
            day += ONE_DAY
        return None

    def last_before(self, day: date) -> date | None:
        """The last day that it was on, before this day."""
        day = min(day - ONE_DAY, date.fromisoformat(self.last_on)) if self.last_on else day - ONE_DAY
        first = date.fromisoformat(self.first_on) if self.first_on else day - timedelta(days=7)
        while day >= first:
            if self.is_on(day):
                return day
            day -= ONE_DAY
        return None

    # ---------- in words ----------
    @property
    def kind_label(self) -> str:
        return KINDS.get(self.kind, "")

    @property
    def day_name(self) -> str:
        return DAYS[self.weekday]

    @property
    def hours(self) -> str:
        """'10:00–13:00', and for whole days 'יום שלם' or '27–30 בנובמבר'."""
        if not self.all_day:
            return f"{self.starts}–{self.ends}"
        if self.repeat != "none" or self.first_on == self.last_on:
            return "יום שלם"
        return span_label(date.fromisoformat(self.first_on), date.fromisoformat(self.last_on))

    @property
    def repeat_label(self) -> str:
        """'כל שבוע, עד 14 בדצמבר 2026'. Empty in something that doesn't repeat."""
        if self.repeat == "none":
            return ""
        last = date.fromisoformat(self.last_on) if self.last_on else None
        return REPEATS[self.repeat] + (f", עד {date_label(last)} {last.year}" if last else "")

    @classmethod
    def from_row(cls, r) -> "Meeting":
        return cls(r["id"], r["course_id"], r["user_id"], r["course_name"] or r["title"], r["kind"], r["weekday"], r["starts"],
                   r["ends"], r["place"], r["first_on"], r["last_on"], r["uid"], r["repeat"], r["notes"])


_SQL = "SELECT m.*, c.name AS course_name FROM meetings m LEFT JOIN courses c ON c.id = m.course_id "
_ORDER = " ORDER BY m.weekday, m.starts, m.ends, m.id"


class Meetings:
    """Reading and changing them, of the courses and of the users."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def get(self, meeting_id: int) -> Meeting:
        """The meeting, or NotFound."""
        row = self.db.execute(_SQL + "WHERE m.id = ?", (meeting_id,)).fetchone()
        if row is None:
            raise NotFound("האירוע לא נמצא")
        return Meeting.from_row(row)

    def editable(self, meeting_id: int, user: User) -> Meeting:
        """The meeting, if this user may change it: an admin for the hours of a course, or the user who added it.
        A lecturer asks for a change through MeetingRequests."""
        meeting = self.get(meeting_id)
        if not meeting.is_own:
            if not user.is_admin:
                raise Forbidden("רק מנהל המערכת יכול לשנות את שעות הקורס")
        elif meeting.user_id != user.id:
            raise NotFound("האירוע לא נמצא")  # private, so nobody else is told that it exists
        return meeting

    def of_course(self, course_id: int) -> list[Meeting]:
        """All the hours of a course, in the order of the week."""
        return [Meeting.from_row(r) for r in self.db.execute(_SQL + "WHERE m.course_id = ?" + _ORDER, (course_id,))]

    def of_user(self, user: User) -> tuple[list[Meeting], list[Meeting]]:
        """What the user's calendar is built from: the hours of their courses and their own events, and apart from them
        the hours that they chose to hide."""
        rows = self.db.execute(
            _SQL + "WHERE m.user_id = :user OR m.course_id IN (SELECT course_id FROM enrollments WHERE user_id = :user) "
            "OR (:admin AND m.course_id IS NOT NULL)" + _ORDER, {"user": user.id, "admin": user.is_admin})
        hidden = {r[0] for r in self.db.execute("SELECT meeting_id FROM hidden_meetings WHERE user_id = ?", (user.id,))}
        meetings = [Meeting.from_row(r) for r in rows]
        return [m for m in meetings if m.id not in hidden], [m for m in meetings if m.id in hidden]

    # ---------- the hours of a course ----------
    def add_to_course(self, course_id: int, kind: str, weekday: str, starts: str, ends: str, place: str = "") -> Meeting:
        """Fixed hours, every week. They show to everyone in the course."""
        return self._add(course_id=course_id, **_named(check_hours(kind, weekday, starts, ends, place)))

    def update_hours(self, meeting_id: int, kind: str, weekday: str, starts: str, ends: str, place: str = "") -> Meeting:
        return self._save(meeting_id, **_named(check_hours(kind, weekday, starts, ends, place)))

    # ---------- events of a user ----------
    def add_own(self, user: User, **fields) -> Meeting:
        """An event in the user's own calendar. The fields are the ones of check_event."""
        return self._add(user_id=user.id, **check_event(**fields))

    def update_own(self, meeting_id: int, **fields) -> Meeting:
        return self._save(meeting_id, **check_event(**fields))

    def move(self, meeting_id: int, was: str, on: str, starts: str, ends: str) -> Meeting:
        """An event was dragged from the day `was` to the day `on`, or to other hours. If it repeats, all its days move."""
        m = self.get(meeting_id)
        before, after = parse_day(was), parse_day(on)
        if m.all_day or not before or not after:
            raise ValidationError("אי אפשר להזיז את האירוע לשם")
        starts, ends = _hours(starts, ends)
        by = after - before
        moved = replace(m, starts=starts, ends=ends, weekday=(m.weekday + by.days) % 7)
        if m.first_on:
            first = (date.fromisoformat(m.first_on) + by).isoformat()
            moved = replace(moved, first_on=first, last_on=first if m.repeat == "none" else m.last_on and max(m.last_on, first))
            if not moved.is_on(after):  # the 1st of every month that was dragged to the 30th, for example: it starts there
                moved = replace(moved, first_on=after.isoformat())
        return self._save(meeting_id, **{name: getattr(moved, name) for name in ("starts", "ends", "weekday", "first_on", "last_on")})

    # ---------- both ----------
    def delete(self, meeting_id: int) -> None:
        self.get(meeting_id)
        self.db.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))
        self.db.commit()

    def set_hidden(self, user: User, meeting_id: int, hidden: bool) -> Meeting:
        """Hide hours of a course from this user's calendar only, or show them again."""
        meeting = self.get(meeting_id)
        if meeting.is_own:
            raise NotFound("האירוע לא נמצא")
        EnrollmentService(self.db).require_member(meeting.course_id, user)
        if hidden:
            self.db.execute("INSERT OR IGNORE INTO hidden_meetings (user_id, meeting_id) VALUES (?, ?)", (user.id, meeting_id))
        else:
            self.db.execute("DELETE FROM hidden_meetings WHERE user_id = ? AND meeting_id = ?", (user.id, meeting_id))
        self.db.commit()
        return meeting

    def _add(self, **values) -> Meeting:
        marks = ", ".join("?" * len(values))
        cur = self.db.execute(f"INSERT INTO meetings ({', '.join(values)}) VALUES ({marks})", tuple(values.values()))
        self.db.commit()
        return self.get(cur.lastrowid)

    def _save(self, meeting_id: int, **values) -> Meeting:
        self.get(meeting_id)
        changes = ", ".join(f"{name} = ?" for name in values)
        self.db.execute(f"UPDATE meetings SET {changes} WHERE id = ?", (*values.values(), meeting_id))
        self.db.commit()
        return self.get(meeting_id)


# ---------- checking what was typed ----------
def check_hours(kind: str = "", weekday: str = "", starts: str = "", ends: str = "", place: str = "") -> tuple:
    """The hours of a course as they are saved: (kind, weekday, starts, ends, place). Or ValidationError."""
    if kind not in KINDS:
        raise ValidationError("צריך לבחור סוג: הרצאה, תרגול, מעבדה או שעת קבלה")
    if str(weekday) not in ("0", "1", "2", "3", "4", "5", "6"):
        raise ValidationError("צריך לבחור יום")
    return kind, int(weekday), *_hours(starts, ends), _place(place)


def _named(hours: tuple) -> dict:
    return dict(zip(("kind", "weekday", "starts", "ends", "place"), hours))


def check_event(title: str = "", on: str = "", starts: str = "", ends: str = "", place: str = "", all_day: bool = False,
                until: str = "", repeat: str = "none", repeat_until: str = "", notes: str = "") -> dict:
    """An event of a user as it is saved, or ValidationError. It has hours on the day `on`, or takes whole days from `on` to
    `until`. `repeat_until` is the last day that it can repeat on, and empty is without an end."""
    title = (title or "").strip()[:100]
    if not title:
        raise ValidationError("צריך לכתוב שם לאירוע")
    first = last = parse_day(on)
    if first is None:
        raise ValidationError("צריך לבחור תאריך")
    if repeat not in REPEATS:
        raise ValidationError("צריך לבחור אם האירוע חוזר")
    if all_day:
        starts = ends = ""
        last = parse_day(until) if (until or "").strip() else first
        if last is None or last < first:
            raise ValidationError("היום האחרון צריך להיות אחרי היום הראשון")
        if repeat != "none" and last != first:
            raise ValidationError("אירוע של כמה ימים לא יכול לחזור על עצמו")
    else:
        starts, ends = _hours(starts, ends)
    if repeat != "none":
        last = parse_day(repeat_until)
        if (repeat_until or "").strip() and (last is None or last < first):
            raise ValidationError("סיום החזרות צריך להיות אחרי היום הראשון")
    return {"title": title, "weekday": weekday_of(first), "starts": starts, "ends": ends, "place": _place(place),
            "first_on": first.isoformat(), "last_on": last.isoformat() if last else "", "repeat": repeat,
            "notes": (notes or "").strip()[:1000]}


def _place(value: str) -> str:
    return (value or "").strip()[:80]


def _hours(starts: str, ends: str) -> tuple[str, str]:
    """The two hours as '09:30'. The end has to come after the start."""
    starts, ends = _hour(starts), _hour(ends)
    if ends <= starts:
        raise ValidationError("שעת הסיום צריכה להיות אחרי שעת ההתחלה")
    return starts, ends


def _hour(value: str) -> str:
    """'9:30' or '09:30' -> '09:30'."""
    match = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?", (value or "").strip())
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        raise ValidationError("צריך לכתוב שעת התחלה ושעת סיום")
    return f"{int(match[1]):02d}:{match[2]}"


# ---------- dates ----------
def parse_day(value: str | None) -> date | None:
    """'2026-11-30' -> a date. None when it isn't one, or when it is too far to be real."""
    try:
        day = date.fromisoformat((value or "").strip())
    except ValueError:
        return None
    return day if 2000 <= day.year <= 2100 else None


def weekday_of(day: date) -> int:
    return (day.weekday() + 1) % 7


def date_label(day: date) -> str:
    """'14 בדצמבר'."""
    return f"{day.day} ב{HEBREW_MONTHS[day.month - 1]}"


def span_label(first: date, last: date, first_year: str = "", last_year: str = "") -> str:
    """'22–28 בנובמבר', or '27 בדצמבר עד 2 בינואר'."""
    end = date_label(last) + last_year
    return f"{first.day}–{end}" if (first.year, first.month) == (last.year, last.month) else f"{date_label(first)}{first_year} עד {end}"
