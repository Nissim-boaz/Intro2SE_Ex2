"""The timetable. A course has fixed hours, and every user gets a day, a week and a month of their own. They are built
each time from the courses the user takes part in (hours, due dates and exams), so a change in a course shows at once.

A user can also add things of their own, which nobody else sees, and hide hours that aren't theirs: a course often has
several practice groups, and a student goes to one of them.
"""
from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable

from ..errors import Forbidden, NotFound, ValidationError
from ..models import Course, User
from .assignments import HEBREW_MONTHS, Assignment, AssignmentService, Submission
from .courses import EnrollmentService
from .gradebook import Exam, ExamService

DAYS = ("ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת")  # a week starts on Sunday
KINDS = {"lecture": "הרצאה", "practice": "תרגול", "lab": "מעבדה", "office": "שעת קבלה"}
ORDINARY_DAY = (8, 16)  # the hours on the side, when nothing starts earlier or ends later


@dataclass(frozen=True)
class Meeting:
    """Hours in the timetable, usually every week: of a course, or that one user added to their own timetable."""

    id: int
    course_id: int | None  # None: a user added it
    user_id: int | None    # None: it belongs to a course
    title: str             # the course's name, or what the user wrote
    kind: str              # a key of KINDS. Empty in what a user added
    weekday: int           # 0 is Sunday
    starts: str            # '10:00'. Empty, like `ends`, in something of whole days, from first_on to last_on
    ends: str
    place: str
    first_on: str = ""     # '2026-11-30'. Only in what a user added: the first and the last day it can be on.
    last_on: str = ""      # Empty is every week without an end, and the same day in both is something that happens once
    uid: str = ""          # the event's id in the calendar that it came from

    @property
    def is_own(self) -> bool:
        return self.course_id is None

    @property
    def once(self) -> bool:
        return not self.all_day and bool(self.first_on) and self.first_on == self.last_on

    @property
    def all_day(self) -> bool:
        return not self.starts

    def is_on(self, day: date) -> bool:
        return ((self.all_day or self.weekday == (day.weekday() + 1) % 7) and (not self.first_on or self.first_on <= day.isoformat())
                and (not self.last_on or day.isoformat() <= self.last_on))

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
        first, last = date.fromisoformat(self.first_on), date.fromisoformat(self.last_on)
        return "יום שלם" if first == last else _span(first, last)

    @classmethod
    def from_row(cls, r) -> "Meeting":
        return cls(r["id"], r["course_id"], r["user_id"], r["course_name"] or r["title"], r["kind"], r["weekday"],
                   r["starts"], r["ends"], r["place"], r["first_on"], r["last_on"], r["uid"])


_SQL = "SELECT m.*, c.name AS course_name FROM meetings m LEFT JOIN courses c ON c.id = m.course_id "
_ORDER = " ORDER BY m.weekday, m.starts, m.ends, m.id"


class Meetings:
    """The fixed hours themselves: of courses, and what users added for themselves."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def get(self, meeting_id: int) -> Meeting:
        """The meeting, or NotFound."""
        row = self.db.execute(_SQL + "WHERE m.id = ?", (meeting_id,)).fetchone()
        if row is None:
            raise NotFound("השעה הזאת לא נמצאה")
        return Meeting.from_row(row)

    def editable(self, meeting_id: int, user: User) -> Meeting:
        """The meeting, if this user may change it: an admin for the hours of a course, or the user who added it.
        A lecturer asks for a change through MeetingRequests."""
        meeting = self.get(meeting_id)
        if not meeting.is_own:
            if not user.is_admin:
                raise Forbidden("רק מנהל המערכת יכול לשנות את שעות הקורס")
        elif meeting.user_id != user.id:
            raise NotFound("השעה הזאת לא נמצאה")  # private, so nobody else is told that it exists
        return meeting

    def of_course(self, course_id: int) -> list[Meeting]:
        """All the hours of a course, in the order of the week."""
        return [Meeting.from_row(r) for r in self.db.execute(_SQL + "WHERE m.course_id = ?" + _ORDER, (course_id,))]

    def of_user(self, user: User) -> tuple[list[Meeting], list[Meeting]]:
        """What the user's week is built from: the hours of their courses and what they added, and apart from them
        the hours that they chose to hide."""
        rows = self.db.execute(
            _SQL + "WHERE m.user_id = :user OR m.course_id IN (SELECT course_id FROM enrollments WHERE user_id = :user) "
            "OR (:admin AND m.course_id IS NOT NULL)" + _ORDER, {"user": user.id, "admin": user.is_admin})
        hidden = {r[0] for r in self.db.execute("SELECT meeting_id FROM hidden_meetings WHERE user_id = ?", (user.id,))}
        meetings = [Meeting.from_row(r) for r in rows]
        return [m for m in meetings if m.id not in hidden], [m for m in meetings if m.id in hidden]

    def add_to_course(self, course_id: int, kind: str, weekday: str, starts: str, ends: str, place: str = "") -> Meeting:
        """Fixed hours of a course. They show to everyone in it."""
        return self._add((course_id, None, "", *check_hours(kind, weekday, starts, ends, place)))

    def add_own(self, user: User, title: str, weekday: str, starts: str, ends: str, place: str = "",
                repeat: str = "weekly", on: str = "", until: str = "") -> Meeting:
        """Something that the user adds to their own timetable: every week, once (repeat="once", on a date), or for
        whole days (repeat="days", from `on` to `until`). Nobody else sees it."""
        when, dates = _own_time(repeat, weekday, starts, ends, on, until)
        return self._add((None, user.id, _title(title), "", *when, _place(place)), dates)

    def _add(self, values: tuple, dates: tuple[str, str] = ("", "")) -> Meeting:
        cur = self.db.execute("INSERT INTO meetings (course_id, user_id, title, kind, weekday, starts, ends, place, first_on, last_on) "
                              "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (*values, *dates))
        self.db.commit()
        return self.get(cur.lastrowid)

    def update(self, meeting_id: int, weekday: str, starts: str, ends: str, place: str = "", kind: str = "",
               title: str = "", repeat: str = "weekly", on: str = "", until: str = "") -> Meeting:
        """Change the hours and the place, and the kind (of a course) or the title (of something the user added)."""
        old = self.get(meeting_id)
        own = old.is_own
        when, dates = _own_time(repeat if own else "weekly", weekday, starts, ends, on, until)
        if not dates[0] and not old.once and not old.all_day:
            dates = old.first_on, old.last_on  # a weekly event keeps its beginning and end
        self.db.execute("UPDATE meetings SET title = ?, kind = ?, weekday = ?, starts = ?, ends = ?, place = ?, first_on = ?, "
                        "last_on = ? WHERE id = ?",
                        (_title(title) if own else "", "" if own else _kind(kind), *when,
                         _place(place), *dates, meeting_id))
        self.db.commit()
        return self.get(meeting_id)

    def delete(self, meeting_id: int) -> None:
        self.get(meeting_id)
        self.db.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))
        self.db.commit()

    def set_hidden(self, user: User, meeting_id: int, hidden: bool) -> Meeting:
        """Hide hours of a course from this user's timetable only, or show them again."""
        meeting = self.get(meeting_id)
        if meeting.is_own:
            raise NotFound("השעה הזאת לא נמצאה")
        EnrollmentService(self.db).require_member(meeting.course_id, user)
        if hidden:
            self.db.execute("INSERT OR IGNORE INTO hidden_meetings (user_id, meeting_id) VALUES (?, ?)", (user.id, meeting_id))
        else:
            self.db.execute("DELETE FROM hidden_meetings WHERE user_id = ? AND meeting_id = ?", (user.id, meeting_id))
        self.db.commit()
        return meeting


# ---------- checking what was typed ----------
def check_hours(kind: str = "", weekday: str = "", starts: str = "", ends: str = "", place: str = "") -> tuple:
    """The fields of a course's hours as they are saved, or ValidationError."""
    return _kind(kind), *_when(weekday, starts, ends), _place(place)


def _title(value: str) -> str:
    title = (value or "").strip()[:100]
    if not title:
        raise ValidationError("צריך לכתוב מה להוסיף למערכת")
    return title


def _kind(value: str) -> str:
    if value not in KINDS:
        raise ValidationError("צריך לבחור סוג: הרצאה, תרגול, מעבדה או שעת קבלה")
    return value


def _place(value: str) -> str:
    return (value or "").strip()[:80]


def _own_time(repeat: str, weekday: str, starts: str, ends: str, on: str, until: str) -> tuple[tuple, tuple[str, str]]:
    """When something of a user happens: (the weekday and the hours), (the first and the last day)."""
    if repeat not in ("once", "days"):
        return _when(weekday, starts, ends), ("", "")
    first = _parse_day(on)
    if first is None:
        raise ValidationError("צריך לבחור תאריך")
    weekday = (first.weekday() + 1) % 7
    if repeat == "once":
        return _when(weekday, starts, ends), (first.isoformat(), first.isoformat())
    last = _parse_day(until) if (until or "").strip() else first
    if last is None or last < first:
        raise ValidationError("היום האחרון צריך להיות אחרי היום הראשון")
    return (weekday, "", ""), (first.isoformat(), last.isoformat())


def _when(weekday, starts: str, ends: str) -> tuple[int, str, str]:
    """The day as a number and the two hours as '09:30'. The end has to come after the start."""
    if str(weekday) not in ("0", "1", "2", "3", "4", "5", "6"):
        raise ValidationError("צריך לבחור יום")
    starts, ends = _hour(starts), _hour(ends)
    if ends <= starts:
        raise ValidationError("שעת הסיום צריכה להיות אחרי שעת ההתחלה")
    return int(weekday), starts, ends


def _hour(value: str) -> str:
    """'9:30' or '09:30' -> '09:30'."""
    match = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?", (value or "").strip())
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        raise ValidationError("צריך לכתוב שעת התחלה ושעת סיום")
    return f"{int(match[1]):02d}:{match[2]}"


def _minutes(hour: str) -> int:
    return int(hour[:2]) * 60 + int(hour[3:])


# ---------- one user's day, week and month ----------
@dataclass(frozen=True)
class Slot:
    """Where a meeting stands in its day. `top` and `length` are in minutes, from the first hour on the side.
    Things at the same time stand side by side, each in a lane of its own."""

    meeting: Meeting
    top: int
    length: int
    lane: int
    lanes: int


@dataclass(frozen=True)
class Due:
    """Something with a date: an assignment to hand in (with what the student submitted), or an exam."""

    course: Course
    assignment: Assignment | None = None
    submission: Submission | None = None
    zero: bool = False
    exam: Exam | None = None

    @property
    def hour(self) -> str:
        """Until when an assignment can be handed in, '23:59'. An exam has only a date."""
        return f"{datetime.fromtimestamp(self.assignment.due_at):%H:%M}" if self.assignment else ""


@dataclass(frozen=True)
class Day:
    date: date
    is_today: bool
    slots: list[Slot]
    dues: list[Due]
    all_day: list[Meeting]  # what takes the whole day, with no hours

    @property
    def name(self) -> str:
        return DAYS[(self.date.weekday() + 1) % 7]


@dataclass(frozen=True)
class Week:
    """What is on the screen: seven days, from Sunday."""

    days: list[Day]
    hours: list[int]       # on the side: 8, 9, 10...
    hidden: list[Meeting]  # what the user chose not to see
    today: date

    view = "week"

    @property
    def first(self) -> date:
        return self.days[0].date

    @property
    def is_current(self) -> bool:
        return self.first <= self.today < self.first + timedelta(days=7)

    @property
    def anchor(self) -> str:
        """The day that brings this page back, also in another view. Empty when today is on it."""
        return "" if self.is_current else self.first.isoformat()

    @property
    def previous(self) -> str:
        return (self.first - timedelta(days=7)).isoformat()

    @property
    def next(self) -> str:
        return (self.first + timedelta(days=7)).isoformat()

    @property
    def is_empty(self) -> bool:
        return not any(d.slots or d.dues or d.all_day for d in self.days)

    @property
    def own(self) -> list[Meeting]:
        """What the user added and is on the page, each once: something of a few days is on all of them."""
        found = {m.id: m for d in self.days for m in [*d.all_day, *(s.meeting for s in d.slots)] if m.is_own}
        return list(found.values())

    @property
    def label(self) -> str:
        """'22–28 בנובמבר', or '27 בדצמבר עד 2 בינואר 2027'. A year shows only when it isn't this year."""
        first, last = self.first, self.first + timedelta(days=6)
        return _span(first, last, f" {first.year}" if first.year not in (last.year, self.today.year) else "",
                     f" {last.year}" if last.year != self.today.year else "")


class OneDay(Week):
    """The same page with a single day on it."""

    view = "day"

    @property
    def is_current(self) -> bool:
        return self.first == self.today

    @property
    def previous(self) -> str:
        return (self.first - timedelta(days=1)).isoformat()

    @property
    def next(self) -> str:
        return (self.first + timedelta(days=1)).isoformat()

    @property
    def label(self) -> str:
        year = f" {self.first.year}" if self.first.year != self.today.year else ""
        return f"יום {self.days[0].name}, {self.first.day} ב{HEBREW_MONTHS[self.first.month - 1]}{year}"


class Month(Week):
    """Whole weeks that have all of a month in them, so a few days of the months around it are there too."""

    view = "month"

    @property
    def weeks(self) -> list[list[Day]]:
        return [self.days[i:i + 7] for i in range(0, len(self.days), 7)]

    @property
    def first(self) -> date:
        """The first of the month. The first week always has it."""
        return next(d.date for d in self.days if d.date.day == 1)

    @property
    def is_current(self) -> bool:
        return (self.first.year, self.first.month) == (self.today.year, self.today.month)

    @property
    def previous(self) -> str:
        return (self.first - timedelta(days=1)).replace(day=1).isoformat()

    @property
    def next(self) -> str:
        return _next_month(self.first).isoformat()

    @property
    def label(self) -> str:
        return f"{HEBREW_MONTHS[self.first.month - 1]} {self.first.year}"


class Timetable:
    """Builds what a user sees in their timetable."""

    def __init__(self, db: sqlite3.Connection, assignments: AssignmentService, clock: Callable[[], float] = time.time):
        self.db = db
        self.assignments = assignments
        self.clock = clock

    # In all three: the one that has this day in it ('2026-11-25'). With no day, or a strange one, it is today.
    def week(self, user: User, day: str | None = "") -> Week:
        return self._build(Week, user, _sunday(self._date(day)), 7)

    def day(self, user: User, day: str | None = "") -> OneDay:
        return self._build(OneDay, user, self._date(day), 1)

    def month(self, user: User, day: str | None = "") -> Month:
        first = self._date(day).replace(day=1)
        start = _sunday(first)
        weeks = -(-(_next_month(first) - start).days // 7)
        return self._build(Month, user, start, weeks * 7)

    def _today(self) -> date:
        return datetime.fromtimestamp(self.clock()).date()

    def _date(self, day: str | None) -> date:
        return _parse_day(day) or self._today()

    def _build(self, page: type[Week], user: User, start: date, count: int) -> Week:
        today = self._today()
        shown, hidden = Meetings(self.db).of_user(user)
        dates = [start + timedelta(days=i) for i in range(count)]
        dues = self._dues(user, set(dates))
        by_day = {d: [m for m in shown if not m.all_day and m.is_on(d)] for d in dates}
        whole = [m for m in shown if m.all_day]
        on_page = [m for meetings in by_day.values() for m in meetings]
        opens = min([ORDINARY_DAY[0]] + [_minutes(m.starts) // 60 for m in on_page])
        closes = max([ORDINARY_DAY[1]] + [-(-_minutes(m.ends) // 60) for m in on_page])
        days = [Day(d, d == today, _side_by_side(by_day[d], opens * 60), dues.get(d, []),
                    [m for m in whole if m.is_on(d)]) for d in dates]
        return page(days, list(range(opens, closes)), hidden, today)

    def _dues(self, user: User, dates: set[date]) -> dict[date, list[Due]]:
        """The exams and the due dates of these days in all the user's courses, by date."""
        result: dict[date, list[Due]] = {}
        for course in EnrollmentService(self.db).courses_for(user):
            for exam in ExamService(self.db).list(course.id):
                if exam.held_on and (on := date.fromisoformat(exam.held_on)) in dates:
                    result.setdefault(on, []).append(Due(course, exam=exam))
            due = [(datetime.fromtimestamp(a.due_at).date(), a) for a in self.assignments.list(course.id)]
            due = [(on, a) for on, a in due if on in dates]
            if due and user.role == "student":
                submitted = self.assignments.my_submissions(course.id, user.id)
                zeros = self.assignments.my_zeros(course.id, user.id)
            else:
                submitted, zeros = {}, set()
            for on, a in due:
                result.setdefault(on, []).append(Due(course, a, submitted.get(a.id), a.id in zeros))
        for items in result.values():  # exams first, and then by the hour
            items.sort(key=lambda d: d.assignment.due_at if d.assignment else 0)
        return result


def _parse_day(value: str | None) -> date | None:
    try:
        day = date.fromisoformat((value or "").strip())
    except ValueError:
        return None
    return day if 2000 <= day.year <= 2100 else None


def _span(first: date, last: date, first_year: str = "", last_year: str = "") -> str:
    """'22–28 בנובמבר', or '27 בדצמבר עד 2 בינואר'."""
    end = f"{last.day} ב{HEBREW_MONTHS[last.month - 1]}{last_year}"
    if (first.year, first.month) == (last.year, last.month):
        return f"{first.day}–{end}"
    return f"{first.day} ב{HEBREW_MONTHS[first.month - 1]}{first_year} עד {end}"


def _sunday(day: date) -> date:
    return day - timedelta(days=(day.weekday() + 1) % 7)


def _next_month(first: date) -> date:
    return (first + timedelta(days=31)).replace(day=1)


def _side_by_side(meetings: list[Meeting], opens: int) -> list[Slot]:
    """Give each meeting of a day a lane. Meetings that overlap share the width of the day. One that starts after all
    the earlier ones have ended gets the whole width."""
    slots: list[Slot] = []
    group: list[tuple[Meeting, int]] = []
    lane_ends: list[str] = []

    def close_group() -> None:
        slots.extend(Slot(m, _minutes(m.starts) - opens, _minutes(m.ends) - _minutes(m.starts), lane, len(lane_ends))
                     for m, lane in group)
        group.clear()
        lane_ends.clear()

    for m in sorted(meetings, key=lambda m: (m.starts, m.ends, m.id)):
        if lane_ends and m.starts >= max(lane_ends):
            close_group()
        lane = next((i for i, end in enumerate(lane_ends) if end <= m.starts), len(lane_ends))
        lane_ends[lane:lane + 1] = [m.ends]
        group.append((m, lane))
    close_group()
    return slots
