"""What happens when a student presses "הגש": find the code that they hand in, download its exact version from GitHub,
read how it was built (the commits and the issues, for the lecturer), and save it all as one submission.

Students usually hand in a Word or PDF file with their names and a link, so the link is looked for inside the file too.
All this is only for assignments in which the lecturer allowed code from GitHub. In the others only a file is handed in."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..errors import ValidationError
from ..models import User
from .assignments import Assignment, AssignmentService, Code, Submission
from .documents import MAX_DOCUMENT
from .github import GitHub, Repo, RepoLink, find_links, links_in_document, pack
from .work_history import WorkHistory

MAX_PROJECTS = 3  # in one submission


class SubmittingService:
    """Takes a submission from a student. Saving it (and work of pairs) is in AssignmentService."""

    def __init__(self, assignments: AssignmentService, github: GitHub | None = None):
        self.assignments = assignments
        self.github = github or GitHub()

    def submit(self, assignment_id: int, student: User, file_name: str = "", upload=None, link: str = "",
               partner_id: int | None = None, remove_file: bool = False) -> tuple[Submission, list[str]]:
        """Hand in a file, a link or both. Returns the submission, and what the student should know about it.

            submitting again: a file that isn't replaced stays, and the code is downloaded again
            a link in the form: its code must open, otherwise nothing is saved
            no link in the form: look for one inside the file. If it doesn't open, the file is saved without the code
            an assignment without code from GitHub: only a file, and a link inside it is only a link
        """
        assignment = self.assignments.get(assignment_id)
        closed = self.assignments.closed_reason(assignment, student.id)
        if closed:
            raise ValidationError(closed)
        if link.strip() and not assignment.allow_github:
            raise ValidationError("במטלה הזו מגישים רק קובץ, בלי קישור ל-GitHub")
        before = self.assignments.submission_of(assignment_id, student.id)
        keep_file = bool(before and before.file_path and not file_name and not remove_file)
        update_code = before and before.repos and assignment.allow_github
        something_new = file_name or link.strip() or update_code or (before and before.partner_id != partner_id)
        if keep_file and not something_new:
            no_link = " ולא כתבת קישור" if assignment.allow_github else ""
            raise ValidationError(f"לא בחרת קובץ חדש{no_link}, ולכן ההגשה נשארה כמו שהיא")

        code, notes = None, []
        if link.strip():
            code = self._from_form(link)
        elif assignment.allow_github:
            name, data = self._document(before if keep_file else None, file_name, upload)
            code = self._from_document(assignment, name, data, notes)
        sub = self.assignments.submit(assignment_id, student, file_name, upload, code, partner_id, keep_file)
        if sub.waiting_for:
            notes.append(f"ל{sub.waiting_for} כבר יש הגשה נפרדת, ולכן ההגשה נשמרה רק אצלך. כדי שתהיה משותפת, צריך להגיש "
                         f"אותה גם מהחשבון של {sub.waiting_for} ולבחור שם אותך")
        return sub, notes

    def _from_form(self, text: str) -> Code:
        """The code of the links that the student typed."""
        links = find_links(text)
        if not links:
            raise ValidationError("זה לא קישור למאגר ב-GitHub. העתק את הכתובת של העמוד הראשי של הפרויקט")
        if len(links) > MAX_PROJECTS:
            raise ValidationError(f"אפשר להגיש עד {MAX_PROJECTS} מאגרים")
        return self._download(links, text.strip()[:1000])

    def _from_document(self, assignment: Assignment, name: str, data: bytes, notes: list[str]) -> Code | None:
        """The code that a submitted document links to, if it is clear which code it is."""
        given = {str(k).lower() for k in find_links(assignment.description)}  # the lecturer's own starting code
        links, is_short = links_in_document(name, data)
        links = [k for k in links if str(k).lower() not in given]
        if not links:
            return None
        # a page with names and links is only the envelope of the code. In a long report some of the links may be to
        # libraries, so several links are taken only if they are all to projects of the same person
        if len(links) > MAX_PROJECTS or (len(links) > 1 and not is_short and len({k.owner.lower() for k in links}) > 1):
            notes.append("במסמך יש כמה קישורים ל-GitHub, ולא ידענו מה מהם הקוד שלך. כתוב את הקישור הנכון בשדה הקישור והגש שוב")
            return None
        try:
            return self._download(links, "")
        except ValidationError as err:
            notes.append(f"הקובץ הוגש, אבל הקוד מהקישור שבתוכו לא נשמר. {err.message}")
            return None

    def _download(self, links: list[RepoLink], typed: str) -> Code:
        snapshots = [self.github.fetch(link) for link in links]
        repos = tuple(s.repo for s in snapshots)
        return Code(typed, repos, pack(snapshots), self._histories(repos, self.assignments.clock()))

    def _histories(self, repos: tuple[Repo, ...], until: float) -> tuple[WorkHistory, ...]:
        """How each project was built, until then. All at once, because the student waits."""
        with ThreadPoolExecutor(MAX_PROJECTS) as pool:
            return tuple(pool.map(lambda repo: self.github.history(repo, until), repos))

    def read_history(self, submission_id: int) -> Submission:
        """Ask GitHub again how the submitted projects were built: for work from before this was saved, or when GitHub
        didn't answer. What it told before stays."""
        sub = self.assignments.get_submission(submission_id)
        now = self._histories(sub.repos, sub.submitted_at)
        self.assignments.save_history(sub, tuple(h.filled_from(before) for h, before in zip(now, sub.history or now)))
        return self.assignments.get_submission(submission_id)

    def _document(self, kept: Submission | None, file_name: str, upload) -> tuple[str, bytes]:
        """The name and the content of the submitted file: the new one, or the one that stays from before. Empty if there
        can't be a link in it, or if it is too big to look."""
        name = kept.file_name if kept else file_name
        if Path(name).suffix.lower() not in (".pdf", ".docx", ".pptx", ".txt", ".md"):
            return name, b""
        if kept:
            with open(self.assignments.files.path(kept.file_path), "rb") as file:
                data = file.read(MAX_DOCUMENT + 1)
        else:
            data = upload.read(MAX_DOCUMENT + 1)
            upload.seek(0)  # it is saved from the beginning afterwards
        return name, data if len(data) <= MAX_DOCUMENT else b""
