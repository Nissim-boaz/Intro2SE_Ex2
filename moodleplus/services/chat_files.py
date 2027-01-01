"""Pictures, videos and documents in the course chat: checking, cleaning, saving and describing them.

The limits keep the chats from filling the disk. People aren't told where they are: whoever passes one gets a short
message that says what to do, without numbers.
"""
import re
import shutil
import sqlite3
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import av
from PIL import Image, ImageOps

from ..errors import NotFound, ValidationError
from ..models import User
from .content import FileStore

MB = 1024 * 1024
MAX_FILES = 10               # in one message
MAX_BYTES = 20 * MB          # one picture or document
MAX_VIDEO = 60 * MB          # one video
MAX_UPLOAD = 80 * MB         # one message with all its files, as it arrives
DAY_BYTES = 200 * MB         # from one person in 24 hours, in all their chats together
COURSE_BYTES = 3 * 1024 * MB  # all the files of one chat
FREE_SPACE = 2 * 1024 * MB   # always left on the disk for the rest of the site
DAY_SECONDS = 24 * 3600

SIDE = 1600                  # the longer side of a saved picture, in pixels
MAX_PIXELS = 50_000_000      # more than this takes too much memory to open
MAX_PNG = MB                 # a screenshot stays PNG, so its text is sharp. A heavier one is a photo, and becomes JPEG

PICTURES = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic", ".heif")
VIDEOS = (".mp4", ".mov", ".m4v", ".webm", ".3gp")
# What browsers can play. A video is not converted, because that would keep the server busy for minutes
VIDEO_CODECS = ("h264", "hevc", "vp8", "vp9", "av1", "libdav1d")
SOUND_CODECS = ("aac", "mp3", "mp3float", "opus", "libopus", "vorbis", "libvorbis")
# Files that don't run by themselves on a double click. That is why .js, .bat, .jar and .html are not here
DOCUMENTS = (".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".csv", ".odt", ".ods", ".odp", ".rtf", ".txt",
             ".md", ".zip", ".py", ".ipynb", ".java", ".c", ".cpp", ".h", ".cs", ".sql", ".json", ".css")

TOO_MUCH = "זה יותר מדי בבת אחת. נסה לשלוח פחות"
TOO_LARGE = "הקובץ גדול מדי בשביל הצ׳אט"
EMPTY = "הקובץ ריק"
WRONG_KIND = "אי אפשר לשלוח בצ׳אט קובץ מהסוג הזה"
UNREADABLE = "לא הצלחנו לפתוח את התמונה הזאת"
LONG_VIDEO = "הסרטון ארוך מדי בשביל הצ׳אט. נסה לקצר אותו"
UNREADABLE_VIDEO = "לא הצלחנו לפתוח את הסרטון הזה"
ENOUGH_TODAY = "שלחת היום הרבה קבצים. אפשר להמשיך מחר"
NO_ROOM = "אין כרגע מקום לקבצים נוספים בצ׳אט"


@dataclass(frozen=True)
class ChatFile:
    """A file that was sent in the chat. Only pictures and videos have a width and a height, and only a video has a
    cover picture (poster) and a length in seconds."""

    id: int
    message_id: int
    name: str
    path: str
    size: int
    width: int
    height: int
    poster: str
    seconds: float

    @property
    def is_video(self) -> bool:
        return bool(self.poster)

    @property
    def is_image(self) -> bool:
        return self.width > 0 and not self.is_video

    @property
    def opens_in_browser(self) -> bool:
        """Pictures, videos and PDF open in the browser. Anything else is downloaded."""
        return self.is_image or self.is_video or self.name.lower().endswith(".pdf")

    def view(self) -> dict:
        """What the browser gets. Not the place on the disk."""
        return {"id": self.id, "name": self.name, "size": self.size, "image": self.is_image,
                "video": self.is_video, "width": self.width, "height": self.height, "seconds": round(self.seconds)}


@dataclass
class _Ready:
    """A file that passed the checks and waits to be saved."""

    name: str
    data: bytes
    width: int = 0
    height: int = 0
    poster: bytes = b""
    seconds: float = 0


def files_label(files: list[ChatFile]) -> str:
    """One line that stands for the files where there is no room to show them: 'תמונה', '3 תמונות' or a document's name."""
    if not files:
        return ""
    if all(f.is_image for f in files):
        return "תמונה" if len(files) == 1 else f"{len(files)} תמונות"
    if all(f.is_video for f in files):
        return "סרטון" if len(files) == 1 else f"{len(files)} סרטונים"
    if all(f.is_image or f.is_video for f in files):
        return f"{len(files)} תמונות וסרטונים"
    return files[0].name if len(files) == 1 else f"{len(files)} קבצים"


class ChatFiles:
    """Saves the files of chat messages and finds them again. ChatService decides who may send and delete."""

    def __init__(self, db: sqlite3.Connection, store: FileStore):
        self.db = db
        self.store = store

    def save(self, course_id: int, sender: User, uploads: list, anonymous: bool) -> list[tuple]:
        """Check all the files and only then save them, so one bad file leaves nothing behind.
        Returns what attach() needs once the message exists."""
        if len(uploads) > MAX_FILES:
            raise ValidationError(TOO_MUCH)
        ready = [self._check(upload) for upload in uploads]
        self._require_room(course_id, sender, sum(len(f.data) for f in ready))
        if anonymous:  # people write their name in the name of the file
            for number, f in enumerate(ready, start=1):
                f.name = ("קובץ" if len(ready) == 1 else f"קובץ {number}") + Path(f.name).suffix
        saved, paths = [], []
        try:
            for f in ready:
                paths.append(self.store.save(f"chat/{course_id}", f.name, f.data))
                saved.append((f.name, paths[-1], len(f.data), f.width, f.height, "", f.seconds))
                if f.poster:
                    paths.append(self.store.save(f"chat/{course_id}", "poster.jpg", f.poster))
                    saved[-1] = (*saved[-1][:5], paths[-1], f.seconds)
        except OSError:
            self.remove(paths)
            raise
        return saved

    def attach(self, message_id: int, saved: list[tuple]) -> None:
        """Connect saved files to their message. The caller commits."""
        self.db.executemany("INSERT INTO message_files (message_id, name, path, size, width, height, poster, seconds) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [(message_id, *row) for row in saved])

    def of(self, message_ids: list[int]) -> dict[int, list[ChatFile]]:
        """The files of each message, in the order they were sent. Messages without files are not in the result."""
        out: dict[int, list[ChatFile]] = {}
        marks = ",".join("?" * len(message_ids))
        for row in self.db.execute(f"SELECT * FROM message_files WHERE message_id IN ({marks}) ORDER BY id", message_ids):
            out.setdefault(row["message_id"], []).append(ChatFile(**row))
        return out

    def get(self, message_id: int, file_id: int) -> ChatFile:
        """One file of a message, or NotFound."""
        for file in self.of([message_id]).get(message_id, []):
            if file.id == file_id:
                return file
        raise NotFound("הקובץ לא נמצא")

    def detach(self, message_id: int) -> list[str]:
        """Forget the files of a message. The caller commits, and then gives the returned paths to remove()."""
        paths = [path for f in self.of([message_id]).get(message_id, []) for path in (f.path, f.poster) if path]
        self.db.execute("DELETE FROM message_files WHERE message_id = ?", (message_id,))
        return paths

    def remove(self, paths: list[str]) -> None:
        """Delete files from the disk."""
        for path in paths:
            self.store.delete(path)

    # ---------- checks ----------
    def _require_room(self, course_id: int, sender: User, size: int) -> None:
        """The daily amount of one person, the total amount of one chat, and the free space on the disk."""
        total = "SELECT COALESCE(SUM(f.size), 0) FROM message_files f JOIN messages m ON m.id = f.message_id WHERE "
        today = self.db.execute(total + "m.sender_id = ? AND m.created_at > ?",
                                (sender.id, time.time() - DAY_SECONDS)).fetchone()[0]
        if today + size > DAY_BYTES:
            raise ValidationError(ENOUGH_TODAY)
        in_chat = self.db.execute(total + "m.course_id = ?", (course_id,)).fetchone()[0]
        self.store.root.mkdir(parents=True, exist_ok=True)
        if in_chat + size > COURSE_BYTES or shutil.disk_usage(self.store.root).free - size < FREE_SPACE:
            raise ValidationError(NO_ROOM)

    @staticmethod
    def _check(upload) -> _Ready:
        """A document is kept as it is. A picture and a video are cleaned first."""
        name = _clean_name(upload.filename or "")
        ending = Path(name).suffix.lower()
        if ending not in PICTURES + VIDEOS + DOCUMENTS:
            raise ValidationError(WRONG_KIND)
        limit, too_large = (MAX_VIDEO, LONG_VIDEO) if ending in VIDEOS else (MAX_BYTES, TOO_LARGE)
        data = upload.stream.read(limit + 1)
        if not data:
            raise ValidationError(EMPTY)
        if len(data) > limit:
            raise ValidationError(too_large)
        if ending in VIDEOS:
            return _clean_video(Path(name).stem, data)
        if ending in DOCUMENTS:
            return _Ready(name, data)
        data, ending, width, height = _clean_picture(data)
        return _Ready(Path(name).stem + ending, data, width, height)


def _clean_name(name: str) -> str:
    """The name without folders and without hidden characters. One of those turns the text around, which can hide
    the real ending of the file."""
    name = re.split(r"[\\/]", name)[-1]
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C").strip()
    return Path(name).stem[:100] + Path(name).suffix if name else ""


def _clean_picture(data: bytes) -> tuple[bytes, str, int, int]:
    """The picture as it is kept: the right way up, no larger than a screen needs, and without what a phone writes
    inside it (where, when and on which device it was taken). Returns the data, the ending, the width and the height."""
    try:
        with Image.open(BytesIO(data)) as image:
            kind = image.format
            image.draft(None, (SIDE, SIDE))  # a large JPEG is read already smaller, which saves time and memory
            if image.width * image.height > MAX_PIXELS:
                raise ValidationError(TOO_LARGE)
            if kind in ("GIF", "WEBP") and image.is_animated:  # changing it would stop the animation
                return data, f".{kind.lower()}", image.width, image.height
            image = ImageOps.exif_transpose(image)
            image.thumbnail((SIDE, SIDE))
            colours = image.info.get("icc_profile")
            image = image.convert("RGBA" if image.has_transparency_data else "RGB")
            image.info = {}
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ValidationError(UNREADABLE) from None
    out = BytesIO()
    if kind != "JPEG":
        image.save(out, "PNG", icc_profile=colours)
        if out.tell() <= MAX_PNG:
            return out.getvalue(), ".png", image.width, image.height
        out = BytesIO()
    if image.mode == "RGBA":  # JPEG has no transparency
        flat = Image.new("RGB", image.size, "white")
        flat.paste(image, mask=image.getchannel("A"))
        image = flat
    image.save(out, "JPEG", quality=84, optimize=True, progressive=True, icc_profile=colours)
    return out.getvalue(), ".jpg", image.width, image.height


def _clean_video(stem: str, data: bytes) -> _Ready:
    """The same picture and sound in a new file, without what a phone writes inside it (like where it was filmed), and
    with the list of its parts at the start, so it begins to play before all of it arrived."""
    try:
        with tempfile.TemporaryDirectory() as folder, av.open(BytesIO(data)) as source:
            kind = "webm" if "webm" in source.format.name else "mp4"
            picture = source.streams.video[0]
            streams = [picture, *source.streams.audio[:1]]
            codecs = [s.codec_context.name for s in streams]
            if codecs[0] not in VIDEO_CODECS or any(name not in SOUND_CODECS for name in codecs[1:]):
                raise ValidationError(UNREADABLE_VIDEO)
            if picture.width * picture.height > MAX_PIXELS:
                raise ValidationError(LONG_VIDEO)
            target, seconds = Path(folder) / f"clean.{kind}", 0.0
            options = {"movflags": "+faststart"} if kind == "mp4" else {}
            with av.open(str(target), "w", options=options) as out:
                copies = {s.index: out.add_stream_from_template(s) for s in streams}
                if codecs[0] == "hevc":
                    copies[picture.index].codec_context.codec_tag = "hvc1"  # without this mark Safari doesn't play it
                for packet in source.demux(*streams):
                    if packet.dts is None:
                        continue
                    if packet.stream is picture and packet.pts is not None:
                        seconds = max(seconds, float((packet.pts + (packet.duration or 0)) * packet.time_base))
                    packet.stream = copies[packet.stream.index]
                    out.mux(packet)
            poster = _cover(target)
            return _Ready(f"{stem}.{kind}", target.read_bytes(), *poster[1], poster[0], seconds)
    except (av.FFmpegError, IndexError, StopIteration, ValueError):
        raise ValidationError(UNREADABLE_VIDEO) from None


def _cover(video: Path) -> tuple[bytes, tuple[int, int]]:
    """The first picture of a video as JPEG, and the size in which the video is seen."""
    with av.open(str(video)) as opened:
        frame = next(opened.decode(video=0))
        image = frame.to_image()
        if frame.rotation:  # a phone that was held upright films on its side and writes how much to turn
            image = image.rotate(frame.rotation, expand=True)
    size = image.size
    image.thumbnail((SIDE // 2, SIDE // 2))
    out = BytesIO()
    image.save(out, "JPEG", quality=80, optimize=True)
    return out.getvalue(), size
