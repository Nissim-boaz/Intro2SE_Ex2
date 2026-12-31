"""Uploading a large recording in small pieces, so a dropped connection doesn't mean starting over.

The file grows on the disk under recording_uploads/. Its size is the only record of how much has arrived, so there is
no counter that could disagree with it. When everything is there, the file moves to its place as a recording.
"""
import shutil
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from ..errors import NotFound, ServiceError, ValidationError
from .content import FileStore
from .recordings import Recording, RecordingService

PIECE_BYTES = 8 * 1024 * 1024
KEEP_SECONDS = 3 * 24 * 3600          # an upload nobody continued is deleted after three days
FREE_SPACE_MARGIN = 2 * 1024 ** 3     # left for the rest of the site, and for the audio extracted for transcription
READ_BYTES = 256 * 1024


class OutOfPlace(ServiceError):
    """The piece doesn't continue what has already arrived. The page asks how much arrived and goes on from there."""

    status = 409


@dataclass
class Upload:
    """An upload in progress. `received` is how many bytes are on the disk."""

    token: str
    course_id: int
    title: str
    filename: str
    mime: str
    size: int
    recording_id: int | None
    received: int


class RecordingUploads:
    """Starts, continues, finishes and cancels uploads. Every upload belongs to the user who started it."""

    def __init__(self, db: sqlite3.Connection, files: FileStore, max_bytes: int, clock=time.time):
        self.db = db
        self.files = files
        self.max_bytes = max_bytes
        self.clock = clock

    def start(self, course_id: int, user_id: int, title: str, filename: str, mime: str, size, modified: str) -> Upload:
        """Open an upload. If the same user already started the same file in this course, continue that one."""
        RecordingService.check_filename(filename)
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise ValidationError("הקובץ ריק")
        if size > self.max_bytes:
            raise ValidationError(f"הקובץ גדול מדי. אפשר להעלות עד {self.max_bytes / 1024 ** 3:.0f} GB")
        self._delete_abandoned()
        fingerprint = f"{filename}|{size}|{modified}"
        row = self.db.execute(
            "SELECT token FROM recording_uploads WHERE course_id = ? AND user_id = ? AND fingerprint = ? "
            "AND recording_id IS NULL", (course_id, user_id, fingerprint)).fetchone()
        token = row["token"] if row else uuid.uuid4().hex
        path = self._path(token)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        if shutil.disk_usage(path.parent).free < size - path.stat().st_size + FREE_SPACE_MARGIN:
            if not row:
                path.unlink()
            raise ValidationError("אין מספיק מקום פנוי בשרת להקלטה הזו")
        if row:
            self.db.execute("UPDATE recording_uploads SET title = ?, updated_at = ? WHERE token = ?",
                            (title, self.clock(), token))
        else:
            self.db.execute(
                "INSERT INTO recording_uploads (token, course_id, user_id, title, filename, mime, size, fingerprint, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (token, course_id, user_id, title, filename, mime, size, fingerprint, self.clock()))
        self.db.commit()
        return self.get(token, user_id)

    def get(self, token: str, user_id: int) -> Upload:
        """The upload, or NotFound (also when it belongs to someone else)."""
        r = self.db.execute("SELECT * FROM recording_uploads WHERE token = ? AND user_id = ?", (token, user_id)).fetchone()
        if r is None:
            raise NotFound("ההעלאה לא נמצאה. בחר את הקובץ שוב")
        path = self._path(token)
        received = r["size"] if r["recording_id"] else path.stat().st_size if path.exists() else 0
        return Upload(token, r["course_id"], r["title"], r["filename"], r["mime"], r["size"], r["recording_id"], received)

    def write(self, token: str, user_id: int, at: int | None, length: int | None, stream) -> int:
        """Write one piece at its place, and return how many bytes have arrived.

        A piece that was already received (its answer got lost on the way) is simply written again. If the connection
        drops in the middle, what arrived stays, and the page continues after it.
        """
        up = self.get(token, user_id)
        if up.recording_id:
            return up.size
        if at is None or not 0 <= at <= up.received:
            raise OutOfPlace("ההעלאה לא רציפה")
        if not length or length > PIECE_BYTES or at + length > up.size:
            raise ValidationError("חלק לא תקין מהקובץ")
        with open(self._path(token), "r+b") as f:
            f.seek(at)
            left = length
            while left:
                data = stream.read(min(READ_BYTES, left))
                if not data:
                    break
                f.write(data)
                left -= len(data)
        self.db.execute("UPDATE recording_uploads SET updated_at = ? WHERE token = ?", (self.clock(), token))
        self.db.commit()
        return self.get(token, user_id).received

    def finish(self, token: str, user_id: int, recordings: RecordingService) -> tuple[Recording, bool]:
        """Turn a complete upload into a draft recording. Returns (recording, is it new).
        Finishing twice gives the same recording, because the answer to the first time may have been lost."""
        up = self.get(token, user_id)
        if up.recording_id:
            return recordings.get(up.recording_id), False
        if up.received != up.size:
            raise OutOfPlace("הקובץ עוד לא הגיע עד הסוף")
        rel = self.files.adopt(f"recordings/{up.course_id}", up.filename, self._path(token))
        rec = recordings.add_stored(up.course_id, up.title, up.filename, up.mime, rel, uploaded_by=user_id)
        self.db.execute("UPDATE recording_uploads SET recording_id = ? WHERE token = ?", (rec.id, token))
        self.db.commit()
        return rec, True

    def cancel(self, token: str, user_id: int) -> None:
        """Stop an upload and delete what arrived."""
        up = self.get(token, user_id)
        if not up.recording_id:
            self._delete(token)

    def _path(self, token: str) -> Path:
        return self.files.path(f"recording_uploads/{token}.part")

    def _delete(self, token: str) -> None:
        self.db.execute("DELETE FROM recording_uploads WHERE token = ?", (token,))
        self.db.commit()
        self._path(token).unlink(missing_ok=True)

    def _delete_abandoned(self) -> None:
        """Delete uploads that nobody touched for KEEP_SECONDS, so they don't fill the disk."""
        rows = self.db.execute("SELECT token FROM recording_uploads WHERE updated_at < ?", (self.clock() - KEEP_SECONDS,))
        for r in rows.fetchall():
            self._delete(r["token"])
