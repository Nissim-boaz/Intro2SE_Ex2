"""Grades of one course: adding, averages, and saving to a JSON file."""
import json
from pathlib import Path

LOWEST, HIGHEST = 0, 100


class Gradebook:
    """The grades of every student in the course."""

    def __init__(self, grades: dict[str, list[float]] | None = None):
        self.grades = grades or {}

    def add_grade(self, student: str, grade: float) -> None:
        """Add a grade. A new student is added to the course."""
        student = student.strip()
        if not student:
            raise ValueError("צריך לכתוב שם")
        if not LOWEST <= grade <= HIGHEST:
            raise ValueError(f"הציון צריך להיות בין {LOWEST} ל-{HIGHEST}")
        self.grades.setdefault(student, []).append(grade)

    def average(self, student: str) -> float:
        """The average of one student. KeyError if there is no such student."""
        grades = self.grades[student]
        return sum(grades) / len(grades)

    def course_average(self) -> float | None:
        """The average of the students' averages, or None when there are no grades yet."""
        if not self.grades:
            return None
        return sum(self.average(student) for student in self.grades) / len(self.grades)

    def save(self, path: Path) -> None:
        """Write everything to a JSON file."""
        path.write_text(json.dumps(self.grades, ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "Gradebook":
        """Read a file that save() wrote. A missing file is an empty course."""
        if not path.exists():
            return cls()
        return cls(json.loads(path.read_text(encoding="utf-8")))
