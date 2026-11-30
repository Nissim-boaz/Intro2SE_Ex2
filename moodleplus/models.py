"""Simple data objects that the services return."""
from dataclasses import dataclass

ROLES = ("admin", "lecturer", "student")
ROLE_LABELS = {"admin": "מנהל מערכת", "lecturer": "מרצה", "student": "סטודנט"}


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
    """A course. `code` is the university course number (it can be empty)."""

    id: int
    code: str
    name: str
    description: str

    @classmethod
    def from_row(cls, row) -> "Course":
        return cls(row["id"], row["code"], row["name"], row["description"])
