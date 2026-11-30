"""Requests to the admins: a student or lecturer opens a request, and an admin replies and updates its status.

A closed request (resolved or rejected) is deleted 7 days after it was closed.
"""
from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from typing import Callable

from ..errors import Forbidden, NotFound, ValidationError
from ..models import User

STATUSES = {
    "new": "חדשה",
    "in_progress": "בטיפול",
    "resolved": "טופלה",
    "rejected": "נדחתה",
}
CLOSED = ("resolved", "rejected")
KEEP_CLOSED_DAYS = 7
TEAM_NAME = "מנהל המערכת"  # what the requester sees when an admin replies without a name
MAX_BODY = 4000


@dataclass(frozen=True)
class SupportRequest:
    """A request to the admins. requester_unseen: there is an update its author hasn't seen yet."""

    id: int
    user_id: int
    user_name: str
    user_role: str
    subject: str
    status: str
    created_at: float
    updated_at: float
    closed_at: float
    requester_unseen: bool

    @property
    def status_label(self) -> str:
        return STATUSES[self.status]

    @property
    def closed(self) -> bool:
        """Resolved or rejected."""
        return self.status in CLOSED

    @property
    def deletes_at(self) -> float:
        """When a closed request will be deleted (0 while it is open)."""
        return self.closed_at + KEEP_CLOSED_DAYS * 86400 if self.closed else 0

    @classmethod
    def from_row(cls, r) -> "SupportRequest":
        return cls(r["id"], r["user_id"], r["user_name"], r["user_role"], r["subject"], r["status"],
                   r["created_at"], r["updated_at"], r["closed_at"], bool(r["requester_unseen"]))


@dataclass(frozen=True)
class RequestEntry:
    """A line in the thread: a message, or a status change (status not empty).

    author_name is what the viewer may see. When an admin replied without a name, the requester gets "מנהל המערכת",
    and admins see the real name and as_team.
    """
    id: int
    author_name: str
    author_is_admin: bool
    mine: bool
    body: str
    status: str
    created_at: float
    as_team: bool = False

    @property
    def status_label(self) -> str:
        return STATUSES.get(self.status, "")


_SELECT = ("SELECT r.*, u.name AS user_name, u.role AS user_role FROM requests r "
           "JOIN users u ON u.id = r.user_id")


class RequestService:
    """Opening, reading and answering requests. Old closed requests are deleted on each read."""

    def __init__(self, db: sqlite3.Connection, clock: Callable[[], float] = time.time):
        self.db = db
        self.clock = clock

    # ---------- opening and reading ----------
    def create(self, user: User, subject: str, body: str) -> SupportRequest:
        """Open a request with a subject and a first message. Admins don't open requests."""
        if user.is_admin:
            raise ValidationError("מנהלי מערכת לא פותחים פניות. הן מגיעות אליהם")
        subject = (subject or "").strip()
        if not subject:
            raise ValidationError("כתוב נושא לפנייה")
        body = self._body(body)
        now = self.clock()
        cur = self.db.execute(
            "INSERT INTO requests (user_id, subject, status, created_at, updated_at) VALUES (?, ?, 'new', ?, ?)",
            (user.id, subject[:200], now, now),
        )
        self._add_entry(cur.lastrowid, user.id, body, "", now)
        self.db.commit()
        return self.get(cur.lastrowid)

    def get(self, request_id: int) -> SupportRequest:
        """The request, or NotFound. Deletes old closed requests first."""
        self.purge()
        row = self.db.execute(_SELECT + " WHERE r.id = ?", (request_id,)).fetchone()
        if row is None:
            raise NotFound("הפנייה לא נמצאה. ייתכן שהיא נסגרה לפני יותר מ-7 ימים ונמחקה")
        return SupportRequest.from_row(row)

    def get_visible(self, request_id: int, viewer: User) -> SupportRequest:
        """Only the person who opened the request and the admins can see it."""
        req = self.get(request_id)
        if not viewer.is_admin and req.user_id != viewer.id:
            raise Forbidden("זו לא הפנייה שלך")
        return req

    def mine(self, user: User) -> list[SupportRequest]:
        """The user's own requests, most recently updated first."""
        self.purge()
        rows = self.db.execute(_SELECT + " WHERE r.user_id = ? ORDER BY r.updated_at DESC", (user.id,))
        return [SupportRequest.from_row(r) for r in rows]

    def all(self, status: str | None = None) -> list[SupportRequest]:
        """For the admins' inbox: open ones first (new before in progress), then closed. Newest update first within each group."""
        self.purge()
        sql, args = _SELECT, ()
        if status == "open":
            sql += " WHERE r.status NOT IN ('resolved', 'rejected')"
        elif status in STATUSES:
            sql += " WHERE r.status = ?"
            args = (status,)
        sql += (" ORDER BY CASE r.status WHEN 'new' THEN 0 WHEN 'in_progress' THEN 1 ELSE 2 END,"
                " r.updated_at DESC")
        return [SupportRequest.from_row(r) for r in self.db.execute(sql, args)]

    def thread(self, request_id: int, viewer: User) -> list[RequestEntry]:
        """The request's messages and status changes, in order, with names as this viewer may see them."""
        rows = self.db.execute(
            "SELECT m.*, u.name AS author_name, u.role AS author_role FROM request_messages m "
            "JOIN users u ON u.id = m.author_id WHERE m.request_id = ? ORDER BY m.id", (request_id,))
        entries = []
        for r in rows:
            as_team = bool(r["as_team"])
            # The name is replaced here, on the server, so it never reaches the requester's browser
            name = TEAM_NAME if as_team and not viewer.is_admin else r["author_name"]
            entries.append(RequestEntry(r["id"], name, r["author_role"] == "admin", r["author_id"] == viewer.id,
                                        r["body"], r["status"], r["created_at"], as_team))
        return entries

    # ---------- replying and status ----------
    def reply(self, request_id: int, author: User, body: str, as_team: bool = False) -> None:
        """Add a reply to an open request. as_team (admins only): the requester sees "מנהל המערכת" instead of the name."""
        req = self.get_visible(request_id, author)
        if req.closed:
            raise ValidationError("הפנייה נסגרה. אם צריך עוד משהו, פתח פנייה חדשה")
        body = self._body(body)
        now = self.clock()
        # An admin's first reply moves a new request to "in progress". The status change is logged before the reply,
        # in the order it happened
        if author.is_admin and req.status == "new":
            self._add_entry(request_id, author.id, "", "in_progress", now)
        self._add_entry(request_id, author.id, body, "", now, as_team=as_team and author.is_admin)
        if author.is_admin:
            self.db.execute(
                "UPDATE requests SET updated_at = ?, requester_unseen = 1, "
                "status = CASE status WHEN 'new' THEN 'in_progress' ELSE status END WHERE id = ?",
                (now, request_id))
        else:
            self.db.execute("UPDATE requests SET updated_at = ? WHERE id = ?", (now, request_id))
        self.db.commit()

    def set_status(self, request_id: int, admin: User, status: str) -> SupportRequest:
        """An admin changes the status. The change shows in the thread, and closing starts the 7-day countdown."""
        if not admin.is_admin:
            raise Forbidden("רק מנהלי מערכת מעדכנים סטטוס של פנייה")
        if status not in STATUSES:
            raise ValidationError("סטטוס לא מוכר")
        req = self.get(request_id)
        if status == req.status:
            return req
        now = self.clock()
        self._add_entry(request_id, admin.id, "", status, now)
        self.db.execute(
            "UPDATE requests SET status = ?, updated_at = ?, closed_at = ?, requester_unseen = 1 WHERE id = ?",
            (status, now, now if status in CLOSED else 0, request_id))
        self.db.commit()
        return self.get(request_id)

    def mark_seen(self, request_id: int, viewer: User) -> None:
        """The requester has seen the latest updates."""
        self.db.execute("UPDATE requests SET requester_unseen = 0 WHERE id = ? AND user_id = ?", (request_id, viewer.id))
        self.db.commit()

    # ---------- counters for the menus ----------
    def badge_for(self, user: User) -> int:
        """For an admin: how many new requests are waiting. For a student or lecturer: how many of their requests have an update they haven't seen."""
        if user.is_admin:
            sql, args = "SELECT COUNT(*) FROM requests WHERE status = 'new'", ()
        else:
            sql, args = "SELECT COUNT(*) FROM requests WHERE user_id = ? AND requester_unseen = 1", (user.id,)
        return self.db.execute(sql, args).fetchone()[0]

    def purge(self) -> int:
        """Delete requests closed more than 7 days ago (and their messages, by CASCADE)."""
        cutoff = self.clock() - KEEP_CLOSED_DAYS * 86400
        cur = self.db.execute("DELETE FROM requests WHERE closed_at > 0 AND closed_at < ?", (cutoff,))
        if cur.rowcount:
            self.db.commit()
        return cur.rowcount

    def _add_entry(self, request_id: int, author_id: int, body: str, status: str, at: float,
                   as_team: bool = False) -> None:
        """Add a line to the thread."""
        self.db.execute(
            "INSERT INTO request_messages (request_id, author_id, body, status, as_team, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (request_id, author_id, body, status, int(as_team), at))

    @staticmethod
    def _body(body: str) -> str:
        """A message body, trimmed. Required, and at most MAX_BODY characters."""
        body = (body or "").strip()
        if not body:
            raise ValidationError("כתוב את תוכן ההודעה")
        if len(body) > MAX_BODY:
            raise ValidationError(f"ההודעה ארוכה מדי (עד {MAX_BODY} תווים)")
        return body
