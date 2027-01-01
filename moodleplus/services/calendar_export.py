"""The timetable for other calendars: the whole of it through a personal link that Google Calendar and the iPhone keep
reading, or one event at a time. Everything is iCalendar, the format that all of them know."""
from __future__ import annotations

import secrets
import sqlite3
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import icalendar

from ..errors import NotFound
from ..models import Course, User
from .assignments import Assignment, AssignmentService
from .courses import CourseService, EnrollmentService
from .gradebook import Exam, ExamService
from .timetable import Meeting, Meetings
from .users import UserService

ZONE_NAME = "Asia/Jerusalem"
ZONE = ZoneInfo(ZONE_NAME)
OUR_MARK = "@moodleplus"  # the end of the id of every event from here, so importing it back is noticed
DAYS_BACK = 28            # how much of the past stays in the other calendar


@dataclass(frozen=True)
class Event:
    """One event as another calendar gets it. Something with no hours has dates, and its end is the day after the last."""

    uid: str
    title: str
    starts: datetime | date
    ends: datetime | date
    place: str = ""
    weekly: bool = False
    until: date | None = None  # the last day of a weekly event, if it has one

    def component(self) -> icalendar.Event:
        event = icalendar.Event()
        event.add("uid", self.uid)
        event.add("summary", self.title)
        event.add("dtstamp", datetime.now(ZoneInfo("UTC")))
        event.add("dtstart", self.starts)
        event.add("dtend", self.ends)
        if self.place:
            event.add("location", self.place)
        if self.weekly:
            event.add("rrule", icalendar.vRecur.from_ical(self._rule()))
        return event

    def _rule(self) -> str:
        if not self.until:
            return "FREQ=WEEKLY"
        end = datetime.combine(self.until, datetime.max.time(), ZONE).astimezone(ZoneInfo("UTC"))
        return f"FREQ=WEEKLY;UNTIL={end:%Y%m%dT%H%M%SZ}"

    def google_link(self) -> str:
        """Opens Google Calendar with the event filled in, ready to be saved."""
        form = "%Y%m%dT%H%M%S" if isinstance(self.starts, datetime) else "%Y%m%d"
        fields = {"action": "TEMPLATE", "text": self.title, "dates": f"{self.starts:{form}}/{self.ends:{form}}", "ctz": ZONE_NAME}
        if self.place:
            fields["location"] = self.place
        if self.weekly:
            fields["recur"] = "RRULE:" + self._rule()
        return "https://calendar.google.com/calendar/render?" + urlencode(fields)


def as_file(events: list[Event]) -> bytes:
    calendar = icalendar.Calendar()
    calendar.add("prodid", "-//Moodle+//Timetable//HE")
    calendar.add("version", "2.0")
    calendar.add("x-wr-calname", "Moodle+")
    calendar.add("x-wr-timezone", ZONE_NAME)
    for event in events:
        calendar.add_component(event.component())
    if events:
        calendar.add_missing_timezones(first_date=date(2026, 1, 1))
    return calendar.to_ical()


class CalendarExport:
    def __init__(self, db: sqlite3.Connection, assignments: AssignmentService, clock: Callable[[], float] = time.time):
        self.db = db
        self.assignments = assignments
        self.clock = clock

    # ---------- what goes out ----------
    def everything(self, user: User) -> bytes:
        """The hours that the user sees, with the due dates and the exams of their courses. No grades and no submissions."""
        since = self._today() - timedelta(days=DAYS_BACK)
        events = [e for m in Meetings(self.db).of_user(user)[0] if (e := self._meeting(m, since))]
        for course in EnrollmentService(self.db).courses_for(user):
            events += [self._exam(x, course) for x in ExamService(self.db).list(course.id)
                       if x.held_on and date.fromisoformat(x.held_on) >= since]
            events += [self._assignment(a, course) for a in self.assignments.list(course.id)
                       if datetime.fromtimestamp(a.due_at).date() >= since]
        return as_file(events)

    def one(self, user: User, kind: str, item_id: int) -> Event:
        """One event, if this user may see it. A weekly one starts from its next time."""
        if kind == "meeting":
            meeting = Meetings(self.db).get(item_id)
            if meeting.is_own and meeting.user_id != user.id:
                raise NotFound("האירוע לא נמצא")
            if not meeting.is_own:
                EnrollmentService(self.db).require_member(meeting.course_id, user)
            return self._meeting(meeting, self._today()) or self._meeting(meeting, date.min)
        if kind not in ("assignment", "exam"):
            raise NotFound("האירוע לא נמצא")
        item = self.assignments.get(item_id) if kind == "assignment" else ExamService(self.db).get(item_id)
        EnrollmentService(self.db).require_member(item.course_id, user)
        course = CourseService(self.db).get(item.course_id)
        if kind == "assignment":
            return self._assignment(item, course)
        if not item.held_on:
            raise NotFound("למבחן הזה עוד אין תאריך")
        return self._exam(item, course)

    def _today(self) -> date:
        return datetime.fromtimestamp(self.clock()).date()

    @staticmethod
    def _meeting(m: Meeting, since: date) -> Event | None:
        """The meeting from its first day after `since`, or None when it ended before."""
        if m.all_day:
            start, last = date.fromisoformat(m.first_on), date.fromisoformat(m.last_on)
            return Event(f"meeting-{m.id}{OUR_MARK}", m.title, start, last + timedelta(days=1), m.place) if last >= since else None
        first = max(since, date.fromisoformat(m.first_on)) if m.first_on else since
        if first == date.min:
            first = date(2026, 1, 1)
        first += timedelta(days=(m.weekday - (first.weekday() + 1)) % 7)
        last = date.fromisoformat(m.last_on) if m.last_on else None
        if last and first > last:
            return None

        def at(hour: str) -> datetime:
            return datetime.combine(first, datetime.strptime(hour, "%H:%M").time(), ZONE)

        title = f"{m.title}, {m.kind_label}" if m.kind else m.title
        return Event(f"meeting-{m.id}{OUR_MARK}", title, at(m.starts), at(m.ends), m.place, not m.once, None if m.once else last)

    @staticmethod
    def _assignment(a: Assignment, course: Course) -> Event:
        """Half an hour that ends when the assignment has to be handed in."""
        due = datetime.fromtimestamp(a.due_at, ZONE)
        return Event(f"assignment-{a.id}{OUR_MARK}", f"להגשה: {a.title}, {course.name}", due - timedelta(minutes=30), due)

    @staticmethod
    def _exam(x: Exam, course: Course) -> Event:
        on = date.fromisoformat(x.held_on)
        return Event(f"exam-{x.id}{OUR_MARK}", f"{x.title}, {course.name}", on, on + timedelta(days=1))

    # ---------- the personal link ----------
    def token(self, user: User) -> str | None:
        """What is in the user's link, or None when there is no link."""
        row = self.db.execute("SELECT token FROM calendar_links WHERE user_id = ?", (user.id,)).fetchone()
        return row["token"] if row else None

    def new_token(self, user: User) -> str:
        """A new link. An earlier one stops working."""
        token = secrets.token_urlsafe(24)
        self.db.execute("INSERT INTO calendar_links (user_id, token) VALUES (?, ?) "
                        "ON CONFLICT (user_id) DO UPDATE SET token = excluded.token", (user.id, token))
        self.db.commit()
        return token

    def close(self, user: User) -> None:
        self.db.execute("DELETE FROM calendar_links WHERE user_id = ?", (user.id,))
        self.db.commit()

    def user_of(self, token: str) -> User:
        """Whose link it is. A calendar isn't signed in, so the secret in the link is all there is."""
        row = self.db.execute("SELECT user_id FROM calendar_links WHERE token = ?", (token,)).fetchone()
        if row is None:
            raise NotFound("הקישור הזה כבר לא פעיל")
        return UserService(self.db).get(row["user_id"])
