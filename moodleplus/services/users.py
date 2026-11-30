"""Managing users, and importing students from a file."""
import csv
import io
import re
import sqlite3
from dataclasses import dataclass

from ..errors import NotFound, ValidationError
from ..models import ROLES, User

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class UserService:
    """Users: create, update, delete, and keep the main admin in place."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def get(self, user_id: int) -> User:
        """The user, or NotFound."""
        row = self.db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise NotFound("המשתמש לא נמצא")
        return User.from_row(row)

    def find_by_email(self, email: str) -> User | None:
        """The user with this email, or None."""
        row = self.db.execute("SELECT * FROM users WHERE email = ?", (email.strip(),)).fetchone()
        return User.from_row(row) if row else None

    def list(self, role: str | None = None) -> list[User]:
        """All users (by role, then name), or only one role."""
        if role:
            rows = self.db.execute("SELECT * FROM users WHERE role = ? ORDER BY name", (role,))
        else:
            rows = self.db.execute("SELECT * FROM users ORDER BY role, name")
        return [User.from_row(r) for r in rows]

    def create(self, email: str, name: str, role: str) -> User:
        """Create a user after checking the email, the name and the role. Emails are stored in lower case."""
        email, name = email.strip().lower(), name.strip()
        if not EMAIL_RE.match(email):
            raise ValidationError("כתובת המייל לא תקינה")
        if not name:
            raise ValidationError("צריך למלא שם")
        if role not in ROLES:
            raise ValidationError("תפקיד לא מוכר")
        if self.find_by_email(email):
            raise ValidationError("כבר יש משתמש עם המייל הזה")
        cur = self.db.execute(
            "INSERT INTO users (email, name, role) VALUES (?, ?, ?)", (email, name, role)
        )
        self.db.commit()
        return self.get(cur.lastrowid)

    def update(self, user_id: int, name: str, role: str, email: str | None = None) -> User:
        """Change name and role, and the email if given (email=None keeps it).
        Changing the email keeps the same account, so courses, grades and attendance stay.
        """
        if role not in ROLES:
            raise ValidationError("תפקיד לא מוכר")
        if not name.strip():
            raise ValidationError("צריך למלא שם")
        user = self.get(user_id)
        if user.is_admin and role != "admin":
            self._keep_one_admin()
        if email is not None:
            email = email.strip().lower()
            if email != user.email:
                if not EMAIL_RE.match(email):
                    raise ValidationError("כתובת המייל לא תקינה")
                if user.email == self.main_admin_email():
                    raise ValidationError("את המייל של מנהל המערכת הראשי משנים בקובץ ההגדרות")
                if self.find_by_email(email):
                    raise ValidationError("המייל הזה כבר שייך למשתמש אחר")
                self.db.execute("UPDATE users SET email = ? WHERE id = ?", (email, user_id))
        self.db.execute("UPDATE users SET name = ?, role = ? WHERE id = ?", (name.strip(), role, user_id))
        # The course role follows the user's role: someone who became a lecturer is a lecturer in all their courses,
        # and the other way round. An admin sees everything anyway, so their enrollments stay as they are
        # (and work again if they stop being admin)
        if role in ("lecturer", "student"):
            self.db.execute("UPDATE enrollments SET role = ? WHERE user_id = ?", (role, user_id))
        self.db.commit()
        return self.get(user_id)

    def delete(self, user_id: int) -> None:
        """Delete a user. The last admin can't be deleted."""
        if self.get(user_id).is_admin:
            self._keep_one_admin()
        self.db.execute("DELETE FROM users WHERE id = ?", (user_id,))
        self.db.commit()

    def _keep_one_admin(self) -> None:
        """Without an admin nobody can manage the site, so at least one always stays."""
        admins = self.db.execute("SELECT COUNT(*) FROM users WHERE role = 'admin'").fetchone()[0]
        if admins <= 1:
            raise ValidationError("זה מנהל המערכת היחיד. כדי לשנות אותו, קודם הפוך משתמש אחר למנהל")

    def ensure(self, email: str, name: str, role: str) -> User:
        """Return the existing user or create one. Used by seed."""
        return self.find_by_email(email) or self.create(email, name, role)

    # The admin's email before we started remembering it in app_settings (the settings' default)
    LEGACY_ADMIN_EMAIL = "admin@example.com"

    def ensure_admin(self, email: str, name: str = "מנהל המערכת") -> User:
        """The email in the settings is always an admin, even if someone changed its role by mistake.

        When ADMIN_EMAIL changes, the previous admin moves to the new address and no second admin is created:
        - the new address doesn't exist yet: just change the admin's email (same account, same data);
        - it already belongs to another user: the old admin's data moves to that user, and the old account is deleted.
        """
        email = email.strip().lower()
        previous = self._setting("admin_email") or self.LEGACY_ADMIN_EMAIL
        if previous != email:
            old, new = self.find_by_email(previous), self.find_by_email(email)
            if old and old.is_admin:
                if new is None:
                    self.db.execute("UPDATE users SET email = ? WHERE id = ?", (email, old.id))
                else:
                    self.merge(old.id, new.id)
        user = self.find_by_email(email)
        if user is None:
            user = self.create(email, name, "admin")
        elif not user.is_admin:
            self.db.execute("UPDATE users SET role = 'admin' WHERE id = ?", (user.id,))
        self._set_setting("admin_email", email)
        self.db.commit()
        return self.get(user.id)

    def merge(self, from_id: int, into_id: int) -> None:
        """Move everything that belongs to user from_id to into_id, then delete from_id.

        Every column in every table that points to users is updated. When the same row already exists for into_id
        (for example, both reacted to the same message), into_id's row is kept.
        """
        tables = [r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        for table in tables:
            for fk in self.db.execute(f"PRAGMA foreign_key_list({table})").fetchall():
                if fk[2] != "users":
                    continue
                col = fk[3]
                self.db.execute(f"UPDATE OR IGNORE {table} SET {col} = ? WHERE {col} = ?", (into_id, from_id))
        self.db.execute("DELETE FROM users WHERE id = ?", (from_id,))  # what didn't move (duplicates) is deleted by CASCADE

    def main_admin_email(self) -> str:
        """The email of the main admin (the one from ADMIN_EMAIL)."""
        return self._setting("admin_email") or ""

    def _setting(self, key: str) -> str | None:
        """Read a value from app_settings."""
        row = self.db.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def _set_setting(self, key: str, value: str) -> None:
        """Write a value to app_settings."""
        self.db.execute("INSERT INTO app_settings (key, value) VALUES (?, ?) "
                        "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))


@dataclass(frozen=True)
class ImportResult:
    """What an import did: new users, users that already existed, skipped rows, and all the users found."""

    created: int
    existing: int
    skipped: list[str]
    users: list[User]


class StudentImporter:
    """Reads a CSV or XLSX with name and email columns and creates students.

    Supported columns: name/שם, or first name + last name, and email/mail/דוא״ל.
    """

    NAME_KEYS = ("name", "full name", "שם", "שם מלא")
    FIRST_KEYS = ("first name", "שם פרטי")
    LAST_KEYS = ("last name", "surname", "שם משפחה")
    EMAIL_KEYS = ("email", "mail", "e-mail", "email address", "דוא״ל", 'דוא"ל', "מייל")

    def __init__(self, users: UserService):
        self.users = users

    def read_rows(self, filename: str, data: bytes) -> list[dict]:
        """The file's rows as dicts, with lower-case column names."""
        if filename.lower().endswith(".xlsx"):
            return self._read_xlsx(data)
        if filename.lower().endswith(".csv"):
            return self._read_csv(data)
        raise ValidationError("אפשר להעלות רק קובץ CSV או XLSX")

    def import_file(self, filename: str, data: bytes) -> ImportResult:
        """Create a student for each row with a valid email that isn't a user yet.
        Row numbers in the skipped list start at 2, like in Excel (row 1 is the header).
        """
        created = existing = 0
        skipped: list[str] = []
        users: list[User] = []
        for i, row in enumerate(self.read_rows(filename, data), start=2):
            name, email = self._extract(row)
            if not email or not EMAIL_RE.match(email):
                skipped.append(f"שורה {i}: אין מייל תקין")
                continue
            user = self.users.find_by_email(email)
            if user:
                existing += 1
            else:
                user = self.users.create(email, name or email.split("@")[0], "student")
                created += 1
            users.append(user)
        return ImportResult(created, existing, skipped, users)

    # --- helpers ---
    @staticmethod
    def _norm(key) -> str:
        """A column name in lower case, without spaces around it or a BOM."""
        return str(key or "").strip().lower().lstrip("﻿")

    def _pick(self, row: dict, keys) -> str:
        """The first non-empty value among these column names."""
        for k in keys:
            if row.get(k):
                return str(row[k]).strip()
        return ""

    def _extract(self, row: dict) -> tuple[str, str]:
        """(name, email) of a row. The name is either one column or first + last."""
        email = self._pick(row, self.EMAIL_KEYS).lower()
        name = self._pick(row, self.NAME_KEYS)
        if not name:
            name = " ".join(p for p in (self._pick(row, self.FIRST_KEYS), self._pick(row, self.LAST_KEYS)) if p)
        return name, email

    def _read_csv(self, data: bytes) -> list[dict]:
        """Read a CSV (utf-8-sig removes the BOM that Excel adds)."""
        text = data.decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text))
        return [{self._norm(k): v for k, v in r.items()} for r in reader]

    def _read_xlsx(self, data: bytes) -> list[dict]:
        """Read the first sheet of an XLSX. The first row is the header; empty rows are skipped."""
        import openpyxl

        ws = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True).active
        rows = ws.iter_rows(values_only=True)
        header = [self._norm(h) for h in next(rows, [])]
        return [dict(zip(header, r)) for r in rows if any(c not in (None, "") for c in r)]
