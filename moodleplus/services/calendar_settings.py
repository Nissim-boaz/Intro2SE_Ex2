"""How each user sees the calendars: which of them show, and in what colour. Like on a phone, every course is a calendar
("course-12"), and there are two more: the user's own events ("mine"), and what came from other calendars ("imported")."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from ..errors import ValidationError
from ..models import User
from .courses import EnrollmentService

COLORS = {"": "אפור", "red": "אדום", "orange": "כתום", "yellow": "צהוב", "green": "ירוק", "blue": "כחול", "purple": "סגול", "brown": "חום"}


@dataclass(frozen=True)
class UserCalendar:
    key: str
    name: str
    shown: bool
    color: str  # a key of COLORS


class CalendarSettings:
    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def of_user(self, user: User) -> list[UserCalendar]:
        """All the calendars that this user has, as they chose to see them."""
        names = {"mine": "האישי שלי"} | {f"course-{c.id}": c.name for c in EnrollmentService(self.db).courses_for(user)}
        if self.db.execute("SELECT 1 FROM meetings WHERE user_id = ? AND uid != ''", (user.id,)).fetchone():
            names["imported"] = "מיומנים אחרים"
        hidden, colors = self.hidden(user), self.colors(user)
        return [UserCalendar(key, name, key not in hidden, colors.get(key, "")) for key, name in names.items()]

    def hidden(self, user: User) -> set[str]:
        return {r[0] for r in self.db.execute("SELECT calendar FROM calendar_settings WHERE user_id = ? AND hidden = 1", (user.id,))}

    def colors(self, user: User) -> dict[str, str]:
        """Only what the user has coloured. The rest is grey."""
        return dict(self.db.execute("SELECT calendar, color FROM calendar_settings WHERE user_id = ? AND color != ''", (user.id,)).fetchall())

    def show(self, user: User, calendar: str, shown: bool) -> None:
        """Show a calendar, or hide it from this user only."""
        self._save(user, calendar, "hidden", int(not shown))

    def paint(self, user: User, calendar: str, color: str) -> None:
        if color not in COLORS:
            raise ValidationError("אין צבע כזה")
        self._save(user, calendar, "color", color)

    def _save(self, user: User, calendar: str, column: str, value) -> None:
        kind, _, number = calendar.partition("-")
        if kind == "course" and number.isdecimal():
            EnrollmentService(self.db).require_member(int(number), user)
        elif calendar not in ("mine", "imported"):
            raise ValidationError("אין יומן כזה")
        self.db.execute(f"INSERT INTO calendar_settings (user_id, calendar, {column}) VALUES (?, ?, ?) "
                        f"ON CONFLICT (user_id, calendar) DO UPDATE SET {column} = excluded.{column}", (user.id, calendar, value))
        self.db.commit()
