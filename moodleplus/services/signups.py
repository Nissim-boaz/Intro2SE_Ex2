"""Sign-up requests: someone who isn't in the system fills in a name, an email and a role, and an admin approves
or rejects.

After approval a normal user is created with that email, and they sign in with Google like everyone else. Someone who
entered another person's email gains nothing: only the owner of that Google account can sign in with it.
"""
from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass

from ..errors import NotFound, ValidationError
from ..models import ROLE_LABELS, User
from .users import EMAIL_RE, UserService

SIGNUP_ROLES = ("student", "lecturer")  # nobody asks to be admin: only an existing admin gives that
MAX_PENDING = 500  # the form is open to everyone, so there is a cap on waiting requests


@dataclass(frozen=True)
class SignupRequest:
    """A request waiting for an admin."""

    id: int
    name: str
    email: str
    role: str
    created_at: float

    @property
    def role_label(self) -> str:
        return ROLE_LABELS[self.role]


class SignupService:
    """Taking sign-up requests, and approving or rejecting them."""

    def __init__(self, db: sqlite3.Connection, clock=time.time):
        self.db = db
        self.clock = clock
        self.users = UserService(db)

    def submit(self, name: str, email: str, role: str) -> SignupRequest:
        """Save a new request after checking the name, email and role, and that the email isn't already known."""
        name, email = (name or "").strip(), (email or "").strip().lower()
        if not name:
            raise ValidationError("כתוב את השם המלא שלך")
        if not EMAIL_RE.match(email):
            raise ValidationError("כתובת המייל לא תקינה")
        if role not in SIGNUP_ROLES:
            raise ValidationError("בחר אם אתה סטודנט או מרצה")
        if self.users.find_by_email(email):
            raise ValidationError("כבר יש לך גישה לאתר. אפשר להתחבר עם Google")
        if self.db.execute("SELECT 1 FROM signup_requests WHERE email = ?", (email,)).fetchone():
            raise ValidationError("כבר שלחת בקשה עם המייל הזה. היא מחכה לאישור של מנהל המערכת")
        if self.count() >= MAX_PENDING:
            raise ValidationError("יש כרגע יותר מדי בקשות שמחכות. נסה שוב מאוחר יותר")
        cur = self.db.execute("INSERT INTO signup_requests (name, email, role, created_at) VALUES (?, ?, ?, ?)",
                              (name[:120], email, role, self.clock()))
        self.db.commit()
        return self.get(cur.lastrowid)

    def get(self, request_id: int) -> SignupRequest:
        """The request, or NotFound (another admin may have handled it already)."""
        row = self.db.execute("SELECT * FROM signup_requests WHERE id = ?", (request_id,)).fetchone()
        if row is None:
            raise NotFound("הבקשה לא נמצאה. אולי מנהל אחר כבר טיפל בה")
        return SignupRequest(row["id"], row["name"], row["email"], row["role"], row["created_at"])

    def pending(self) -> list[SignupRequest]:
        """All waiting requests, oldest first."""
        rows = self.db.execute("SELECT * FROM signup_requests ORDER BY created_at")
        return [SignupRequest(r["id"], r["name"], r["email"], r["role"], r["created_at"]) for r in rows]

    def count(self) -> int:
        """How many requests are waiting."""
        return self.db.execute("SELECT COUNT(*) FROM signup_requests").fetchone()[0]

    def approve(self, request_id: int, role: str | None = None) -> User:
        """Create the user (the admin can change the requested role) and delete the request."""
        req = self.get(request_id)
        role = role or req.role
        if role not in ("student", "lecturer", "admin"):
            raise ValidationError("תפקיד לא מוכר")
        user = self.users.find_by_email(req.email) or self.users.create(req.email, req.name, role)
        self.db.execute("DELETE FROM signup_requests WHERE id = ?", (request_id,))
        self.db.commit()
        return user

    def reject(self, request_id: int) -> None:
        """Delete the request."""
        self.get(request_id)
        self.db.execute("DELETE FROM signup_requests WHERE id = ?", (request_id,))
        self.db.commit()
