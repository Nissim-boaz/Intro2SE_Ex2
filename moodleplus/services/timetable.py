"""The calendar of one user: a day, a week, a month, a year, a list of what comes next, and a search. It is built each time
from the courses the user takes part in (hours, due dates and exams) and from the user's own events, so a change in a course
shows at once."""
from __future__ import annotations

import itertools
import sqlite3
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable

from ..models import Course, User
from .assignments import HEBREW_MONTHS, Assignment, AssignmentService, Submission
from .calendar_settings import CalendarSettings
from .courses import EnrollmentService
from .gradebook import Exam, ExamService
from .meetings import DAYS, ONE_DAY, Meeting, Meetings, date_label, parse_day, span_label, weekday_of

MORNING = 8        # the hour that a page opens on, when nothing in it starts earlier
LANES = 3          # how many things a day of the month has room for
LIST_DAYS = 30     # how far one page of the list goes


# ---------- what is on a day ----------
@dataclass(frozen=True)
class Slot:
    """Where a meeting stands in its day. `top` and `length` are in minutes, from midnight.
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
    def title(self) -> str:
        return (self.assignment or self.exam).title

    @property
    def key(self) -> str:
        return f"assignment-{self.assignment.id}" if self.assignment else f"exam-{self.exam.id}"

    @property
    def calendar(self) -> str:
        return f"course-{self.course.id}"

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
        return DAYS[weekday_of(self.date)]

    @property
    def label(self) -> str:
        """'יום רביעי, 25 בנובמבר 2026'."""
        return f"יום {self.name}, {date_label(self.date)} {self.date.year}"

    @property
    def is_empty(self) -> bool:
        return not (self.slots or self.dues or self.all_day)


@dataclass(frozen=True)
class Bar:
    """Something in a row of days: from which column (1 is the first), over how many, and in which lane. Something of a few
    days is one bar over all of them. `begins` and `ends` are False when the rest of it is outside of the row."""

    item: Meeting | Due
    column: int
    span: int
    lane: int
    begins: bool = True
    ends: bool = True


@dataclass(frozen=True)
class Row:
    """A week of the month."""

    days: list[Day]
    bars: list[Bar]
    more: list[int]  # how many things had no room, in each of the seven days


# ---------- pages ----------
@dataclass(frozen=True)
class Page:
    """What is on the screen: some days, and the one that was chosen in them."""

    days: list[Day]
    hidden: list[Meeting]  # the groups that the user chose not to see
    today: date
    focus: date            # the day that was asked for, or today

    view = ""

    @property
    def is_current(self) -> bool:
        return any(d.is_today for d in self.days)

    @property
    def is_empty(self) -> bool:
        return all(d.is_empty for d in self.days)

    @property
    def items(self) -> list[Meeting | Due]:
        """Everything on the page, each thing once: a lecture of every week is on many days of a month."""
        everything = (item for d in self.days for item in [*d.all_day, *d.dues, *(s.meeting for s in d.slots)])
        return list({item.key: item for item in everything}.values())

    @property
    def strip(self) -> list[date]:
        """The seven days of the week of the chosen day."""
        sunday = _sunday(self.focus)
        return [sunday + timedelta(days=i) for i in range(7)]

    @property
    def opens_at(self) -> int:
        """The hour to begin from, so nothing of the page is left above the screen."""
        return min([MORNING] + [s.top // 60 for d in self.days for s in d.slots])

    @property
    def bars(self) -> list[Bar]:
        """What stands above the hours: whole days, due dates and exams."""
        return _arrange(self.days)


class OneDay(Page):
    view = "day"

    @property
    def previous(self) -> str:
        return (self.focus - ONE_DAY).isoformat()

    @property
    def next(self) -> str:
        return (self.focus + ONE_DAY).isoformat()

    @property
    def label(self) -> str:
        return f"יום {self.days[0].name}, {date_label(self.focus)}{self._year(self.focus)}"

    def _year(self, day: date) -> str:
        return f" {day.year}" if day.year != self.today.year else ""


class Week(OneDay):
    """Seven days, from Sunday."""

    view = "week"

    @property
    def previous(self) -> str:
        return (self.focus - timedelta(days=7)).isoformat()

    @property
    def next(self) -> str:
        return (self.focus + timedelta(days=7)).isoformat()

    @property
    def label(self) -> str:
        """'22–28 בנובמבר', or '27 בדצמבר עד 2 בינואר 2027'. A year shows only when it isn't this year."""
        first, last = self.days[0].date, self.days[-1].date
        return span_label(first, last, self._year(first) if first.year != last.year else "", self._year(last))


class Month(Page):
    """Whole weeks that have all of a month in them, so a few days of the months around it are there too."""

    view = "month"

    @property
    def first(self) -> date:
        return self.focus.replace(day=1)

    @property
    def rows(self) -> list[Row]:
        weeks = [self.days[i:i + 7] for i in range(0, len(self.days), 7)]
        result = []
        for days in weeks:
            bars, more = _arrange(days, with_hours=True), [0] * 7
            for bar in bars:
                for column in range(bar.column, bar.column + bar.span) if bar.lane >= LANES else ():
                    more[column - 1] += 1
            result.append(Row(days, [b for b in bars if b.lane < LANES], more))
        return result

    @property
    def is_current(self) -> bool:
        return self.first == self.today.replace(day=1)

    @property
    def previous(self) -> str:
        return self._day_in((self.first - ONE_DAY).replace(day=1))

    @property
    def next(self) -> str:
        return self._day_in(_next_month(self.first))

    def _day_in(self, first: date) -> str:
        """Which day is chosen after moving to another month: today if it is there, or else the 1st."""
        return (self.today if first == self.today.replace(day=1) else first).isoformat()

    @property
    def label(self) -> str:
        return f"{HEBREW_MONTHS[self.first.month - 1]} {self.first.year}"


@dataclass(frozen=True)
class SmallMonth:
    """A month on the page of a year: only its numbers."""

    first: date
    today: date

    @property
    def name(self) -> str:
        return HEBREW_MONTHS[self.first.month - 1]

    @property
    def blanks(self) -> int:
        """How many places are empty before the 1st."""
        return weekday_of(self.first)

    @property
    def length(self) -> int:
        return (_next_month(self.first) - self.first).days

    @property
    def is_current(self) -> bool:
        return self.first == self.today.replace(day=1)


class Year(Page):
    view = "year"

    @property
    def months(self) -> list[SmallMonth]:
        return [SmallMonth(date(self.focus.year, n, 1), self.today) for n in range(1, 13)]

    @property
    def is_current(self) -> bool:
        return self.focus.year == self.today.year

    @property
    def previous(self) -> str:
        return self._in(self.focus.year - 1)

    @property
    def next(self) -> str:
        return self._in(self.focus.year + 1)

    def _in(self, year: int) -> str:
        return self.focus.replace(year=year, day=min(self.focus.day, 28)).isoformat()

    @property
    def label(self) -> str:
        return str(self.focus.year)


class Listing(Page):
    """A list of days, and only of those that have something in them."""

    view = "list"
    label = "רשימה"

    @property
    def next(self) -> str:
        return (self.focus + timedelta(days=LIST_DAYS)).isoformat()


# ---------- building them ----------
class Timetable:
    """Builds what a user sees in their calendar."""

    def __init__(self, db: sqlite3.Connection, assignments: AssignmentService, clock: Callable[[], float] = time.time):
        self.db = db
        self.assignments = assignments
        self.clock = clock

    # In all of them: the page that has this day in it ('2026-11-25'). With no day, or a strange one, it is today.
    def day(self, user: User, day: str | None = "") -> OneDay:
        focus = self._date(day)
        return self._build(OneDay, user, focus, focus, 1)

    def week(self, user: User, day: str | None = "") -> Week:
        focus = self._date(day)
        return self._build(Week, user, focus, _sunday(focus), 7)

    def month(self, user: User, day: str | None = "") -> Month:
        focus = self._date(day)
        first = focus.replace(day=1)
        weeks = -(-(_next_month(first) - _sunday(first)).days // 7)
        return self._build(Month, user, focus, _sunday(first), weeks * 7)

    def year(self, user: User, day: str | None = "") -> Year:
        return Year([], self._shown(user)[1], self._today(), self._date(day))

    def upcoming(self, user: User, day: str | None = "") -> Listing:
        """The days from this one on that have something in them."""
        focus = self._date(day)
        page = self._build(Listing, user, focus, focus, LIST_DAYS)
        return Listing([d for d in page.days if not d.is_empty], page.hidden, page.today, focus)

    def search(self, user: User, text: str) -> Listing:
        """Everything that has all of these words in its name, its course, its place or its notes. Each thing is there once:
        the next time that it is on, and after all of those, what is already over."""
        words, today = (text or "").casefold().split(), self._today()
        meetings, hidden = self._shown(user)
        found: dict[date, tuple[list[Meeting], list[Due]]] = {}

        def has(*texts: str) -> bool:
            return bool(words) and all(w in " ".join(texts).casefold() for w in words)

        for m in meetings:
            if has(m.title, m.kind_label, m.place, m.notes):
                found.setdefault(m.next_on(today) or m.last_before(today) or today, ([], []))[0].append(m)
        for on, due in self._dues(user) if words else ():
            if has(due.title, due.course.name):
                found.setdefault(on, ([], []))[1].append(due)
        coming = sorted(on for on in found if on >= today)
        days = [self._day(on, *found[on]) for on in coming + sorted((on for on in found if on < today), reverse=True)]
        return Listing(days, hidden, today, today)

    # ---------- the parts ----------
    def _today(self) -> date:
        return datetime.fromtimestamp(self.clock()).date()

    def _date(self, day: str | None) -> date:
        return parse_day(day) or self._today()

    def _shown(self, user: User) -> tuple[list[Meeting], list[Meeting]]:
        """The meetings in the calendars that the user sees, and the groups that they hid."""
        shown, hidden = Meetings(self.db).of_user(user)
        off = CalendarSettings(self.db).hidden(user)
        return [m for m in shown if m.calendar not in off], hidden

    def _build(self, page: type[Page], user: User, focus: date, start: date, count: int) -> Page:
        end = start + timedelta(days=count - 1)
        shown, hidden = self._shown(user)
        near = [m for m in shown if (not m.first_on or m.first_on <= end.isoformat()) and (not m.last_on or m.last_on >= start.isoformat())]
        dues: dict[date, list[Due]] = {}
        for on, due in self._dues(user, start, end):
            dues.setdefault(on, []).append(due)
        dates = [start + timedelta(days=i) for i in range(count)]
        return page([self._day(d, [m for m in near if m.is_on(d)], dues.get(d, [])) for d in dates], hidden, self._today(), focus)

    def _day(self, on: date, meetings: list[Meeting], dues: list[Due]) -> Day:
        dues = sorted(dues, key=lambda d: d.assignment.due_at if d.assignment else 0)  # exams first, and then by the hour
        return Day(on, on == self._today(), _side_by_side([m for m in meetings if not m.all_day]), dues, [m for m in meetings if m.all_day])

    def _dues(self, user: User, start: date = date.min, end: date = date.max) -> list[tuple[date, Due]]:
        """The exams and the due dates of these days, in the courses that the user sees."""
        result, off = [], CalendarSettings(self.db).hidden(user)
        for course in EnrollmentService(self.db).courses_for(user):
            if f"course-{course.id}" in off:
                continue
            exams = [(date.fromisoformat(x.held_on), Due(course, exam=x)) for x in ExamService(self.db).list(course.id) if x.held_on]
            result += [(on, x) for on, x in exams if start <= on <= end]
            due = [(datetime.fromtimestamp(a.due_at).date(), a) for a in self.assignments.list(course.id)]
            due = [(on, a) for on, a in due if start <= on <= end]
            submitted, zeros = {}, set()
            if due and user.role == "student":
                submitted = self.assignments.my_submissions(course.id, user.id)
                zeros = self.assignments.my_zeros(course.id, user.id)
            result += [(on, Due(course, a, submitted.get(a.id), a.id in zeros)) for on, a in due]
        return result


def _sunday(day: date) -> date:
    return day - timedelta(days=weekday_of(day))


def _next_month(first: date) -> date:
    return (first + timedelta(days=31)).replace(day=1)


def _minutes(hour: str) -> int:
    return int(hour[:2]) * 60 + int(hour[3:])


def _side_by_side(meetings: list[Meeting]) -> list[Slot]:
    """Give each meeting of a day a lane. Meetings that overlap share the width of the day. One that starts after all
    the earlier ones have ended gets the whole width."""
    slots: list[Slot] = []
    group: list[tuple[Meeting, int]] = []
    lane_ends: list[str] = []

    def close_group() -> None:
        slots.extend(Slot(m, _minutes(m.starts), _minutes(m.ends) - _minutes(m.starts), lane, len(lane_ends)) for m, lane in group)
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


def _arrange(days: list[Day], with_hours: bool = False) -> list[Bar]:
    """The bars of a row of days. Each one takes the first lane that is free in all of its days."""
    bars: list[Bar] = []
    taken: set[tuple[int, int]] = set()  # column and lane
    for column, day in enumerate(days, 1):
        for item in [*day.all_day, *day.dues, *(s.meeting for s in day.slots if with_hours)]:
            long = isinstance(item, Meeting) and item.all_day and item.repeat == "none"
            if long and column > 1 and item in days[column - 2].all_day:
                continue  # its bar began on an earlier day
            span = 1
            while long and column + span <= len(days) and item in days[column + span - 1].all_day:
                span += 1
            columns = range(column, column + span)
            lane = next(n for n in itertools.count() if not any((c, n) in taken for c in columns))
            taken.update((c, lane) for c in columns)
            begins = not long or item.first_on == day.date.isoformat()
            ends = not long or item.last_on == days[column + span - 2].date.isoformat()
            bars.append(Bar(item, column, span, lane, begins, ends))
    return bars
