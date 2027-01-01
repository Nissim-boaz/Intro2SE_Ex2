"""Simple data objects that the services return."""
import re
from dataclasses import dataclass

ROLES = ("admin", "lecturer", "student")
ROLE_LABELS = {"admin": "מנהל מערכת", "lecturer": "מרצה", "student": "סטודנט"}

# Titles that can come before a name. Compared without quote marks, so ד"ר, ד״ר and דר' all match
TITLES = {"דר", "דוקטור", "פרופ", "פרופסור", "מר", "גב", "גברת", "dr", "prof", "mr", "mrs", "ms"}


def _is_title(word: str) -> bool:
    return re.sub(r"[\"'.״׳]", "", word).lower() in TITLES


def greeting_name(name: str) -> str:
    """The name for "שלום, ...": the first name, or the title and the last name ("ד״ר לוי")."""
    words = name.split()
    if not words:
        return ""
    if _is_title(words[0]) and len(words) > 1:
        return f"{words[0]} {words[-1]}"
    return words[0]


def name_initial(name: str) -> str:
    """The letter for the avatar: the first letter of the name, skipping a title like ד״ר."""
    words = [w for w in name.split() if not _is_title(w)] or name.split()
    return words[0][:1] if words else ""


@dataclass(frozen=True)
class User:
    """A user of the site. `role` is the site-wide role: admin, lecturer or student."""

    id: int
    email: str
    name: str
    role: str

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def is_lecturer(self) -> bool:
        return self.role == "lecturer"

    @property
    def role_label(self) -> str:
        """The role's name in Hebrew, for display."""
        return ROLE_LABELS[self.role]

    @classmethod
    def from_row(cls, row) -> "User":
        return cls(row["id"], row["email"], row["name"], row["role"])


@dataclass(frozen=True)
class Course:
    """A course. `code` is the university course number (it can be empty).
    `credits` say how much the course counts in a student's average (0: nobody wrote it)."""

    id: int
    code: str
    name: str
    description: str
    credits: float = 0

    @classmethod
    def from_row(cls, row) -> "Course":
        return cls(row["id"], row["code"], row["name"], row["description"], row["credits"])
