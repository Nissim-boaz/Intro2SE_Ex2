"""Changes that a lecturer asks for in the fixed hours of a course. Only an admin changes the hours themselves, so until
an admin approves, nobody else sees any difference."""
from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass

from ..errors import NotFound, ValidationError
from ..models import User
from .courses import EnrollmentService
from .timetable import Meeting, Meetings, check_hours

ACTIONS = {"add": "להוסיף", "change": "לשנות", "delete": "למחוק"}


@dataclass(frozen=True)
class MeetingRequest:
    """One change that a lecturer asked for. `meeting` is what there is now, and `wanted` is what was asked for."""

    id: int
    course_id: int
    course_name: str
    by_name: str
    action: str              # a key of ACTIONS
    meeting: Meeting | None  # None in a request to add
    wanted: Meeting
    rejected: bool
    answer: str              # why it was rejected, if the admin wrote it

    @property
    def action_label(self) -> str:
        return ACTIONS[self.action]


_SQL = ("SELECT r.*, c.name AS course_name, u.name AS by_name FROM meeting_requests r "
        "JOIN courses c ON c.id = r.course_id JOIN users u ON u.id = r.user_id ")


class MeetingRequests:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.meetings = Meetings(db)

    def ask(self, course_id: int, user: User, action: str, meeting_id: int | None = None, **fields) -> MeetingRequest:
        """A lecturer of the course asks to add, change or delete hours. An earlier request about the same hours is
        replaced, so an admin never gets two that contradict each other."""
        EnrollmentService(self.db).require_manager(course_id, user)
        current = None
        if action != "add":
            current = self.meetings.get(meeting_id)
            if current.course_id != course_id:
                raise NotFound("השעה הזאת לא נמצאה")
        values = check_hours(**fields) if action != "delete" else _values(current)
        if action == "change" and values == _values(current):
            raise ValidationError("לא שינית כלום בשעות")
        if current:
            self.db.execute("DELETE FROM meeting_requests WHERE meeting_id = ?", (current.id,))
        cur = self.db.execute(
            "INSERT INTO meeting_requests (course_id, user_id, action, meeting_id, kind, weekday, starts, ends, place, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (course_id, user.id, action, current.id if current else None, *values, time.time()))
        self.db.commit()
        return self.get(cur.lastrowid)

    def get(self, request_id: int) -> MeetingRequest:
        found = self._find("WHERE r.id = ?", request_id)
        if not found:
            raise NotFound("הבקשה הזאת כבר לא קיימת")
        return found[0]

    def pending(self) -> list[MeetingRequest]:
        """What waits for an admin, in all the courses. The oldest is first."""
        return self._find("WHERE r.rejected = 0")

    def of_course(self, course_id: int) -> list[MeetingRequest]:
        """What waits in one course, and what was rejected and the lecturer hasn't removed yet."""
        return self._find("WHERE r.course_id = ?", course_id)

    def count(self, course_id: int | None = None) -> int:
        """How many wait for an admin: in one course, or in all of them."""
        return self.db.execute("SELECT COUNT(*) FROM meeting_requests WHERE rejected = 0 AND (? IS NULL OR course_id = ?)",
                               (course_id, course_id)).fetchone()[0]

    def approve(self, request_id: int, **corrected) -> None:
        """Do what was asked. With other hours, what the admin corrected is saved instead."""
        request = self._waiting(request_id)
        values = check_hours(**corrected) if corrected and request.action != "delete" else _values(request.wanted)
        # Taking the request away first means that a second click finds nothing, and doesn't add the hours twice
        if not self.db.execute("DELETE FROM meeting_requests WHERE id = ? AND rejected = 0", (request_id,)).rowcount:
            raise NotFound("הבקשה הזאת כבר לא קיימת")
        if request.action == "add":
            self.db.execute("INSERT INTO meetings (course_id, kind, weekday, starts, ends, place) VALUES (?, ?, ?, ?, ?, ?)",
                            (request.course_id, *values))
        elif request.action == "change":
            self.db.execute("UPDATE meetings SET kind = ?, weekday = ?, starts = ?, ends = ?, place = ? WHERE id = ?",
                            (*values, request.meeting.id))
        else:
            self.db.execute("DELETE FROM meetings WHERE id = ?", (request.meeting.id,))
        self.db.commit()

    def reject(self, request_id: int, answer: str = "") -> None:
        """Refuse it. It stays on the lecturer's page, with the reason, until the lecturer removes it."""
        self._waiting(request_id)
        self.db.execute("UPDATE meeting_requests SET rejected = 1, answer = ? WHERE id = ?",
                        ((answer or "").strip()[:300], request_id))
        self.db.commit()

    def remove(self, request_id: int) -> None:
        """The lecturer takes a request back, or removes one that was rejected. The route checks who."""
        self.db.execute("DELETE FROM meeting_requests WHERE id = ?", (request_id,))
        self.db.commit()

    def _waiting(self, request_id: int) -> MeetingRequest:
        request = self.get(request_id)
        if request.rejected:
            raise NotFound("הבקשה הזאת כבר נדחתה")
        return request

    def _find(self, where: str, *args) -> list[MeetingRequest]:
        return [MeetingRequest(
            r["id"], r["course_id"], r["course_name"], r["by_name"], r["action"],
            self.meetings.get(r["meeting_id"]) if r["meeting_id"] else None,
            Meeting(0, r["course_id"], None, r["course_name"], r["kind"], r["weekday"], r["starts"], r["ends"], r["place"]),
            bool(r["rejected"]), r["answer"],
        ) for r in self.db.execute(_SQL + where + " ORDER BY r.id", args).fetchall()]


def _values(m: Meeting) -> tuple:
    return m.kind, m.weekday, m.starts, m.ends, m.place
