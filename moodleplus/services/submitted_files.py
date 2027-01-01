"""The files of one submission, to read on the site without downloading: what is inside a ZIP or a project from GitHub,
or the one file that was submitted. The files are only shown, and nothing in them runs."""
from __future__ import annotations

import zipfile
import zlib
from pathlib import Path, PurePosixPath

from .documents import decode_text, is_text
from .projects import CODES, LIBRARIES, README, importance, natural, project_files

MOST_BYTES = 50 * 1024 * 1024  # a bigger file isn't opened on the site, only downloaded with the whole submission
# files that the browser opens by itself, or that can only be downloaded
NOT_TEXT = {".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".ipynb", ".rar", ".7z",
            ".png", ".jpg", ".jpeg", ".webp", ".heic", ".heif", ".gif", ".mp4", ".mov", ".mp3"}


class SubmittedFiles:
    """The files by name. saved: the submitted file and the code from GitHub, each with its name and where it is kept."""

    def __init__(self, saved: list[tuple[str, Path]]):
        self._places: dict[str, tuple[Path, str]] = {}  # name -> (the kept file, the entry inside it if it is a ZIP)
        self._order: dict[str, int] = {}                # name -> what to open first
        for name, path in saved:
            entries = self._entries(path) if name.lower().endswith(".zip") else []
            for f in entries:
                self._places.setdefault(f.path, (path, f.info.filename))
                self._order.setdefault(f.path, {README: 0, CODES: 1}.get(importance(f), 2))
            if not entries:
                self._places.setdefault(name, (path, ""))
                self._order.setdefault(name, 3)
        self.names = sorted(self._places, key=_folders_first)

    @staticmethod
    def _entries(path: Path) -> list:
        """The files in a ZIP, without libraries. Empty if it can't be opened."""
        try:
            with zipfile.ZipFile(path) as archive:
                return [f for f in project_files(archive) if not f.folders & LIBRARIES]
        except (zipfile.BadZipFile, OSError):
            return []

    @property
    def first(self) -> str:
        """What to open first: the README, and without one a code file."""
        return min(self.names, key=lambda name: self._order[name], default="")

    def read(self, name: str) -> bytes | None:
        """The content of a file, or None if there is no such file, or if it is damaged or too big to open here."""
        path, entry = self._places.get(name, (None, ""))
        if path is None:
            return None
        try:
            if not entry:
                return path.read_bytes() if path.stat().st_size <= MOST_BYTES else None
            with zipfile.ZipFile(path) as archive:
                if archive.getinfo(entry).file_size > MOST_BYTES:
                    return None
                with archive.open(entry) as stream:
                    return stream.read(MOST_BYTES)
        except (zipfile.BadZipFile, zlib.error, NotImplementedError, RuntimeError, OSError, EOFError):  # damaged, or a password
            return None


def text_of(name: str, data: bytes) -> str | None:
    """The file as text, to show on a page. None if it isn't a text file."""
    ext = PurePosixPath(name).suffix.lower()
    return decode_text(data) if ext not in NOT_TEXT and is_text(ext, data) else None


def _folders_first(name: str) -> list:
    """A sort key like GitHub's list: in every folder, the folders come before the files."""
    *folders, file = PurePosixPath(name).parts
    return [(0, natural(folder)) for folder in folders] + [(1, natural(file))]
