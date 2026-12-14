"""A personal chat look: the wallpaper (a colour, a pattern or your own image) and the colour of your own messages.

Each user chooses for themselves, for one chat or for all their chats. A choice for a specific chat wins over the
general one. Other course members don't see anyone else's choices.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ..errors import ValidationError
from ..models import User
from .content import FileStore

ALL_CHATS = 0  # the course_id of the general choice
WALLPAPERS = {
    "doodles": "ברירת המחדל",
    "plain": "בלי רקע",
    "sand": "חול",
    "mint": "מנטה",
    "sky": "שמיים",
    "lavender": "לבנדר",
    "rose": "ורד",
    "slate": "צפחה",
    "image": "תמונה משלך",
}
BUBBLES = {
    "brand": "כחול",
    "sky": "תכלת",
    "navy": "כחול כהה",
    "green": "ירוק בהיר",
    "olive": "ירוק זית",
    "teal": "טורקיז",
    "purple": "סגול",
    "lilac": "לילך",
    "pink": "ורוד",
    "red": "אדום",
    "orange": "כתום",
    "peach": "אפרסק",
    "brown": "חום",
    "graphite": "גרפיט",
}
DEFAULT_WALLPAPER = "doodles"
DEFAULT_BUBBLE = "brand"
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif")
MAX_IMAGE = 8 * 1024 * 1024


@dataclass(frozen=True)
class ChatTheme:
    """The look a user sees in one chat, after combining the per-chat and the general choice."""

    wallpaper: str
    bubble: str
    image_path: str     # only when wallpaper is "image"
    image_version: int  # changes with each new image, so the browser doesn't show the old one from its cache
    custom_here: bool   # this chat has its own choice (not only the general one)


class ChatThemeService:
    """Saving and reading each user's chat look."""

    def __init__(self, db: sqlite3.Connection, files: FileStore):
        self.db = db
        self.files = files

    def _row(self, user_id: int, course_id: int):
        """The user's saved row for a course (or for ALL_CHATS), or None."""
        return self.db.execute("SELECT * FROM chat_themes WHERE user_id = ? AND course_id = ?",
                               (user_id, course_id)).fetchone()

    def get(self, user: User, course_id: int) -> ChatTheme:
        """The look for this chat. For each of wallpaper and colour: the per-chat choice, else the general one,
        else the default. An image wallpaper whose file is missing falls back to the default.
        """
        here, everywhere = self._row(user.id, course_id), self._row(user.id, ALL_CHATS)

        def pick(field):
            for row in (here, everywhere):
                if row and row[field]:
                    return row
            return None

        wall_row, bubble_row = pick("wallpaper"), pick("bubble")
        wallpaper = wall_row["wallpaper"] if wall_row else DEFAULT_WALLPAPER
        image = wall_row["image_path"] if wall_row and wallpaper == "image" else ""
        if wallpaper == "image" and not image:
            wallpaper = DEFAULT_WALLPAPER
        return ChatTheme(wallpaper, bubble_row["bubble"] if bubble_row else DEFAULT_BUBBLE, image,
                         wall_row["version"] if wall_row else 0,
                         bool(here and (here["wallpaper"] or here["bubble"])))

    def save(self, user: User, course_id: int, everywhere: bool, wallpaper: str | None = None,
             bubble: str | None = None, image_name: str = "", image=None) -> ChatTheme:
        """Save only what was sent (None = leave as is). With everywhere=True the choice is saved as the general one,
        and the same choice is cleared from every chat that had its own, so it applies in all chats."""
        self._check(wallpaper, bubble, image_name)
        target = ALL_CHATS if everywhere else course_id
        image_path = self._store_image(user, image_name, image) if wallpaper == "image" else ""
        self.db.execute("INSERT OR IGNORE INTO chat_themes (user_id, course_id) VALUES (?, ?)", (user.id, target))
        if wallpaper is not None:
            old = self._row(user.id, target)["image_path"]
            self.db.execute("UPDATE chat_themes SET wallpaper = ?, image_path = ?, version = version + 1 "
                            "WHERE user_id = ? AND course_id = ?", (wallpaper, image_path, user.id, target))
            self._forget_image(user.id, old)
        if bubble is not None:
            self.db.execute("UPDATE chat_themes SET bubble = ? WHERE user_id = ? AND course_id = ?",
                            (bubble, user.id, target))
        if everywhere:
            self._clear_per_chat(user.id, wallpaper=wallpaper is not None, bubble=bubble is not None)
        self.db.commit()
        return self.get(user, course_id)

    @staticmethod
    def _check(wallpaper: str | None, bubble: str | None, image_name: str) -> None:
        """Reject an unknown wallpaper or colour, and an image wallpaper without an image file."""
        if wallpaper is not None and wallpaper not in WALLPAPERS:
            raise ValidationError("הרקע לא מוכר")
        if bubble is not None and bubble not in BUBBLES:
            raise ValidationError("הצבע לא מוכר")
        if wallpaper == "image":
            if not image_name:
                raise ValidationError("בחר תמונה לרקע")
            if not image_name.lower().endswith(IMAGE_EXT):
                raise ValidationError("הרקע צריך להיות תמונה (JPG, PNG, WEBP או GIF)")

    def _store_image(self, user: User, image_name: str, image) -> str:
        """Save the uploaded wallpaper and return its path. A file over MAX_IMAGE is deleted and refused."""
        image_path = self.files.save_stream(f"wallpapers/{user.id}", image_name, image)
        if self.files.path(image_path).stat().st_size > MAX_IMAGE:
            self.files.delete(image_path)
            raise ValidationError("התמונה גדולה מדי. אפשר עד 8MB")
        return image_path

    def _clear_per_chat(self, user_id: int, wallpaper: bool, bubble: bool) -> None:
        """Clear the user's per-chat wallpaper and/or colour, so the general choice shows in every chat."""
        if wallpaper:
            olds = [r[0] for r in self.db.execute(
                "SELECT image_path FROM chat_themes WHERE user_id = ? AND course_id != 0", (user_id,))]
            self.db.execute("UPDATE chat_themes SET wallpaper = '', image_path = '' WHERE user_id = ? AND course_id != 0",
                            (user_id,))
            for old in olds:
                self._forget_image(user_id, old)
        if bubble:
            self.db.execute("UPDATE chat_themes SET bubble = '' WHERE user_id = ? AND course_id != 0", (user_id,))

    def reset(self, user: User, course_id: int, everywhere: bool) -> ChatTheme:
        """Back to the default: in this chat (it then follows the general choice again), or in all chats."""
        rows = self.db.execute(
            "SELECT image_path FROM chat_themes WHERE user_id = ?" + ("" if everywhere else " AND course_id = ?"),
            (user.id,) if everywhere else (user.id, course_id)).fetchall()
        self.db.execute("DELETE FROM chat_themes WHERE user_id = ?" + ("" if everywhere else " AND course_id = ?"),
                        (user.id,) if everywhere else (user.id, course_id))
        for (old,) in rows:
            self._forget_image(user.id, old)
        self.db.commit()
        return self.get(user, course_id)

    def image_file(self, user: User, course_id: int) -> Path | None:
        """The path of the user's wallpaper image in this chat, or None."""
        theme = self.get(user, course_id)
        return self.files.path(theme.image_path) if theme.image_path else None

    def _forget_image(self, user_id: int, rel: str) -> None:
        """Delete an old image file, unless one of the user's chats still uses it."""
        if not rel:
            return
        used = self.db.execute("SELECT 1 FROM chat_themes WHERE user_id = ? AND image_path = ?", (user_id, rel)).fetchone()
        if not used:
            self.files.delete(rel)
