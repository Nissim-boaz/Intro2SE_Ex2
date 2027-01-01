"""The course chat: messages, replies with a quote, anonymity and reactions."""
import sqlite3
import time

from ..errors import Forbidden, NotFound, ValidationError
from ..models import User
from .chat_files import files_label

ANONYMOUS_NAME = "אנונימי"
DELETED_TEXT = "ההודעה נמחקה"
LOCKED_TEXT = "הצ׳אט מושתק. כרגע רק המרצה יכול לשלוח הודעות"
# The default reaction row, before the user has a history. Any other emoji can be used too
REACTIONS = ("👍", "❤️", "😂", "👎", "😢", "🙏")
MAX_LENGTH = 2000


def is_single_emoji(value: str) -> bool:
    """Exactly one emoji: also a compound one (skin tone, flag, a ZWJ family, keycap 1️⃣), but not normal text."""
    import unicodedata

    if not value or len(value) > 16 or any(ch.isspace() for ch in value):
        return False
    keycap = "⃣" in value
    has_symbol = False
    for ch in value:
        cat = unicodedata.category(ch)
        if cat == "So":
            has_symbol = True
        elif cat in ("Sk", "Mn", "Me", "Cf"):   # skin tone, FE0F, keycap, ZWJ
            continue
        elif keycap and ch in "0123456789#*":
            has_symbol = True
        else:
            return False                         # letters, digits, punctuation
    # At most one "base" emoji, except ZWJ sequences and flags (two Regional Indicators)
    base = [ch for ch in value if unicodedata.category(ch) == "So"]
    regional = all(0x1F1E6 <= ord(ch) <= 0x1F1FF for ch in base) and len(base) == 2
    if len(base) > 1 and "‍" not in value and not regional:
        return False
    return has_symbol


def touch_message(db: sqlite3.Connection, message_id: int) -> None:
    """Mark the message as changed, so everyone's next poll gets it again."""
    db.execute("UPDATE messages SET updated_at = ? WHERE id = ?", (time.time(), message_id))


class SenderMask:
    """Decides what a given viewer sees as the sender. Only an admin sees who sent an anonymous message."""

    @staticmethod
    def name_for(viewer: User, sender_id: int, sender_name: str, anonymous: bool) -> str:
        """The sender's name, "אנונימי", or (for an admin) "אנונימי (name)"."""
        if not anonymous:
            return sender_name
        if viewer.is_admin:
            return f"{ANONYMOUS_NAME} ({sender_name})"
        return ANONYMOUS_NAME

    @staticmethod
    def reveals_identity(viewer: User, anonymous: bool) -> bool:
        """May this viewer know who sent the message?"""
        return viewer.is_admin or not anonymous


class ChatService:
    """Sending, listing, searching, pinning, starring, muting and deleting chat messages."""

    def __init__(self, db: sqlite3.Connection, poll_reader=None, files=None):
        self.db = db
        self.poll_reader = poll_reader  # PollService, to attach polls to messages
        self.files = files              # ChatFiles, for messages with pictures, videos and documents

    def get_row(self, message_id: int):
        """The message's row, or NotFound."""
        row = self.db.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
        if row is None:
            raise NotFound("ההודעה לא נמצאה")
        return row

    def send(self, course_id: int, sender: User, body: str, reply_to_id: int | None = None,
             anonymous: bool = False, poll_id: int | None = None, uploads: list | None = None) -> int:
        """Send a message, with or without files (or post a poll). A student can't send while the chat is muted.
        Returns the new id."""
        if sender.role == "student" and self.is_locked(course_id):
            raise Forbidden(LOCKED_TEXT)
        body = (body or "").strip()
        if not body and poll_id is None and not uploads:
            raise ValidationError("אי אפשר לשלוח הודעה ריקה")
        if len(body) > MAX_LENGTH:
            raise ValidationError(f"ההודעה ארוכה מדי. אפשר עד {MAX_LENGTH} תווים")
        if reply_to_id is not None:
            parent = self.get_row(reply_to_id)
            if parent["course_id"] != course_id:
                raise ValidationError("אפשר להגיב רק להודעה מהקורס הזה")
        saved = self.files.save(course_id, sender, uploads, anonymous) if uploads else []
        now = time.time()
        cur = self.db.execute(
            "INSERT INTO messages (course_id, sender_id, body, reply_to_id, is_anonymous, poll_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (course_id, sender.id, body, reply_to_id, 1 if anonymous else 0, poll_id, now, now),
        )
        message_id = cur.lastrowid
        if saved:
            self.files.attach(message_id, saved)
        self.db.commit()
        return message_id

    def list_messages(self, course_id: int, viewer: User, since: float | None = None, limit: int = 300,
                      from_id: int | None = None) -> list[dict]:
        """Messages as the viewer may see them. The sender's identity doesn't leave here if it isn't allowed.

        Default: the latest messages. since: only what changed (polling).
        from_id: all messages from a given one on, to jump to an old search result.
        """
        rows = self._fetch(course_id, since, limit, from_id)
        if not rows:
            return []
        ids = [r["id"] for r in rows]
        reactions = self._reactions_for(ids, viewer)
        replies = self._reply_previews([r["reply_to_id"] for r in rows if r["reply_to_id"]], viewer)
        marks = ",".join("?" * len(ids))
        stars = {r[0] for r in self.db.execute(
            f"SELECT message_id FROM message_stars WHERE user_id = ? AND message_id IN ({marks})", [viewer.id, *ids])}
        files = self._files_of(ids)
        views = [self._view(r, viewer, reactions.get(r["id"]), replies.get(r["reply_to_id"]), files.get(r["id"], []))
                 for r in rows]
        for v in views:
            v["starred"] = v["id"] in stars and not v["deleted"]
        return views

    def _fetch(self, course_id: int, since: float | None, limit: int, from_id: int | None) -> list:
        """The message rows, oldest first: the last `limit`, or `limit` from from_id on. since: only changed ones."""
        sql = (
            "SELECT m.*, u.name AS sender_name, u.role AS sender_role FROM messages m "
            "JOIN users u ON u.id = m.sender_id WHERE m.course_id = ?"
        )
        args: list = [course_id]
        if since:
            sql += " AND m.updated_at > ?"
            args.append(since)
        if from_id is not None:
            sql += " AND m.id >= ? ORDER BY m.id ASC LIMIT ?"
            args += [from_id, limit]
            return self.db.execute(sql, args).fetchall()
        sql += " ORDER BY m.id DESC LIMIT ?"
        args.append(limit)
        return list(reversed(self.db.execute(sql, args).fetchall()))

    def _files_of(self, message_ids: list[int]) -> dict:
        """The files of each message that has some."""
        return self.files.of(message_ids) if self.files else {}

    @staticmethod
    def _brief(r, viewer: User, files: list) -> dict:
        """A short form of a message for the starred and search lists, with the same anonymous-sender masking."""
        return {
            "id": r["id"],
            "text": r["body"] or r["question"] or files_label(files),
            "is_poll": bool(r["question"]) and not r["body"],
            "created_at": r["created_at"],
            "mine": r["sender_id"] == viewer.id,
            "sender_name": SenderMask.name_for(viewer, r["sender_id"], r["sender_name"], bool(r["is_anonymous"])),
        }

    # ---------- stars: personal bookmarks, like WhatsApp ----------
    def set_star(self, message_id: int, user: User, starred: bool) -> None:
        """Star or unstar a message for this user."""
        row = self.get_row(message_id)
        if starred and row["deleted"]:
            raise ValidationError("אי אפשר לסמן הודעה שנמחקה")
        if starred:
            self.db.execute("INSERT OR IGNORE INTO message_stars (user_id, message_id, starred_at) VALUES (?, ?, ?)",
                            (user.id, message_id, time.time()))
        else:
            self.db.execute("DELETE FROM message_stars WHERE user_id = ? AND message_id = ?", (user.id, message_id))
        self.db.commit()

    def starred(self, course_id: int, viewer: User) -> list[dict]:
        """The messages the viewer starred in the course, newest first, with the same anonymous-sender masking."""
        rows = self.db.execute(
            "SELECT m.id, m.body, m.created_at, m.sender_id, m.is_anonymous, u.name AS sender_name, p.question "
            "FROM message_stars s JOIN messages m ON m.id = s.message_id JOIN users u ON u.id = m.sender_id "
            "LEFT JOIN polls p ON p.id = m.poll_id "
            "WHERE s.user_id = ? AND m.course_id = ? AND m.deleted = 0 ORDER BY m.id DESC",
            (viewer.id, course_id),
        ).fetchall()
        files = self._files_of([r["id"] for r in rows])
        return [self._brief(r, viewer, files.get(r["id"], [])) for r in rows]

    # ---------- pinned messages (course lecturer only; the route checks who) ----------
    MAX_PINS = 3

    def set_pinned(self, message_id: int, pinned: bool) -> int | None:
        """Pin or unpin. With 3 pinned already, the oldest one drops out. Returns the id of the one that dropped, if any."""
        row = self.get_row(message_id)
        if row["deleted"]:
            raise ValidationError("אי אפשר לנעוץ הודעה שנמחקה")
        replaced = None
        if pinned and not row["pinned_at"]:
            current = self.db.execute(
                "SELECT id FROM messages WHERE course_id = ? AND pinned_at > 0 AND deleted = 0 ORDER BY pinned_at",
                (row["course_id"],),
            ).fetchall()
            if len(current) >= self.MAX_PINS:
                replaced = current[0]["id"]
                self.db.execute("UPDATE messages SET pinned_at = 0 WHERE id = ?", (replaced,))
                touch_message(self.db, replaced)
        self.db.execute("UPDATE messages SET pinned_at = ? WHERE id = ?", (time.time() if pinned else 0, message_id))
        touch_message(self.db, message_id)
        self.db.commit()
        return replaced

    def pinned(self, course_id: int, viewer: User) -> list[dict]:
        """The pinned messages, newest pin first, with the same anonymous-sender masking as the chat."""
        rows = self.db.execute(
            "SELECT m.id, m.body, m.sender_id, m.is_anonymous, u.name AS sender_name, p.question "
            "FROM messages m JOIN users u ON u.id = m.sender_id LEFT JOIN polls p ON p.id = m.poll_id "
            "WHERE m.course_id = ? AND m.pinned_at > 0 AND m.deleted = 0 ORDER BY m.pinned_at DESC LIMIT ?",
            (course_id, self.MAX_PINS),
        ).fetchall()
        files = self._files_of([r["id"] for r in rows])
        return [
            {
                "id": r["id"],
                "text": ("סקר: " + r["question"]) if r["question"] and not r["body"]
                        else (r["body"] or files_label(files.get(r["id"], [])))[:200],
                "mine": r["sender_id"] == viewer.id,
                "sender_name": SenderMask.name_for(viewer, r["sender_id"], r["sender_name"], bool(r["is_anonymous"])),
            }
            for r in rows
        ]

    # ---------- search ----------
    def search(self, course_id: int, viewer: User, query: str, limit: int = 50) -> list[dict]:
        """Search the message text, the poll questions and the names of the documents, newest first.

        Only the content is searched, not the sender's name, so a search can't reveal who wrote an anonymous message.
        The results go through the same sender masking as the chat itself.
        """
        query = (query or "").strip()
        if len(query) < 2:
            return []
        pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        rows = self.db.execute(
            "SELECT m.id, m.body, m.created_at, m.sender_id, m.is_anonymous, u.name AS sender_name, p.question, "
            "(SELECT f.name FROM message_files f WHERE f.message_id = m.id AND f.width = 0 "
            " AND f.name LIKE ? ESCAPE '\\' LIMIT 1) AS document "
            "FROM messages m JOIN users u ON u.id = m.sender_id LEFT JOIN polls p ON p.id = m.poll_id "
            "WHERE m.course_id = ? AND m.deleted = 0 "
            "AND (m.body LIKE ? ESCAPE '\\' OR p.question LIKE ? ESCAPE '\\' OR document IS NOT NULL) "
            "ORDER BY m.id DESC LIMIT ?",
            (pattern, course_id, pattern, pattern, limit),
        ).fetchall()
        results = [self._brief(r, viewer, []) for r in rows]
        for result, r in zip(results, rows):
            if r["document"] and query.lower() not in result["text"].lower():
                result["text"] = r["document"]  # the words were found in the name of a document
        return results

    # ---------- mute: only the lecturer and the admin may post ----------
    def is_locked(self, course_id: int) -> bool:
        """Is the chat muted for students?"""
        row = self.db.execute("SELECT chat_locked FROM courses WHERE id = ?", (course_id,)).fetchone()
        return bool(row and row["chat_locked"])

    def set_locked(self, course_id: int, locked: bool) -> None:
        """The permission (the course's lecturer or an admin) is checked in the route.
        While muted, students can still react, vote and delete their own messages.
        """
        self.db.execute("UPDATE courses SET chat_locked = ? WHERE id = ?", (1 if locked else 0, course_id))
        self.db.commit()

    def delete(self, message_id: int, user: User) -> None:
        """The sender deletes their own message. An admin can delete any message (to handle harassment).

        The message doesn't disappear: it is replaced by "ההודעה נמחקה", like in WhatsApp, so replies that quoted it still make sense.
        """
        row = self.get_row(message_id)
        if row["sender_id"] != user.id and not user.is_admin:
            raise Forbidden("אפשר למחוק רק הודעות שלך")
        if row["deleted"]:
            return
        self.db.execute("UPDATE messages SET deleted = 1, body = '', pinned_at = 0 WHERE id = ?", (message_id,))
        self.db.execute("DELETE FROM message_reactions WHERE message_id = ?", (message_id,))
        paths = self.files.detach(message_id) if self.files else []
        touch_message(self.db, message_id)
        self.db.commit()
        if paths:
            self.files.remove(paths)

    # ---------- helpers ----------
    def _view(self, r, viewer: User, reactions, reply, files: list) -> dict:
        """One message as this viewer may see it: hidden sender details, reactions, the quoted reply, the poll and
        the files."""
        anonymous = bool(r["is_anonymous"])
        reveal = SenderMask.reveals_identity(viewer, anonymous)
        deleted = bool(r["deleted"])
        view = {
            "id": r["id"],
            "body": "" if deleted else r["body"],
            "deleted": deleted,
            "created_at": r["created_at"],
            "mine": r["sender_id"] == viewer.id,
            "anonymous": anonymous,
            "sender_name": SenderMask.name_for(viewer, r["sender_id"], r["sender_name"], anonymous),
            "sender_is_lecturer": reveal and r["sender_role"] == "lecturer",
            "reply_to": None if deleted else reply,
            "reactions": {"summary": [], "mine": None} if deleted else (reactions or {"summary": [], "mine": None}),
            "poll": None,
            "files": [f.view() for f in files],
            "files_label": files_label(files),
            "can_delete": not deleted and (r["sender_id"] == viewer.id or viewer.is_admin),
            "pinned": bool(r["pinned_at"]) and not deleted,
        }
        if reveal:
            view["sender_id"] = r["sender_id"]
        if r["poll_id"] and self.poll_reader and not deleted:
            view["poll"] = self.poll_reader.results(r["poll_id"], viewer)
        return view

    def _reply_previews(self, ids: list[int], viewer: User) -> dict:
        """A short preview of each quoted message, by id."""
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        rows = self.db.execute(
            f"SELECT m.id, m.body, m.sender_id, m.is_anonymous, m.poll_id, m.deleted, u.name AS sender_name "
            f"FROM messages m JOIN users u ON u.id = m.sender_id WHERE m.id IN ({marks})",
            ids,
        )
        files = self._files_of(ids)
        out = {}
        for r in rows:
            if r["deleted"]:
                body = DELETED_TEXT
            else:
                body = r["body"] or ("סקר" if r["poll_id"] else files_label(files.get(r["id"], [])))
            out[r["id"]] = {
                "id": r["id"],
                "sender_name": SenderMask.name_for(viewer, r["sender_id"], r["sender_name"], bool(r["is_anonymous"])),
                "body": body[:140],
            }
        return out

    def _reactions_for(self, ids: list[int], viewer: User) -> dict:
        """For each message: the reaction counts (most common first) and the viewer's own reaction."""
        marks = ",".join("?" * len(ids))
        rows = self.db.execute(
            f"SELECT message_id, user_id, emoji FROM message_reactions WHERE message_id IN ({marks})", ids
        )
        out: dict[int, dict] = {}
        for r in rows:
            entry = out.setdefault(r["message_id"], {"counts": {}, "mine": None})
            entry["counts"][r["emoji"]] = entry["counts"].get(r["emoji"], 0) + 1
            if r["user_id"] == viewer.id:
                entry["mine"] = r["emoji"]
        # Most common first. On a tie, the default ones in their order, then the rest
        order = {e: i for i, e in enumerate(REACTIONS)}

        def rank(item):
            emoji, count = item
            return (-count, order.get(emoji, len(order)), emoji)

        return {
            mid: {"summary": [[e, c] for e, c in sorted(v["counts"].items(), key=rank)], "mine": v["mine"]}
            for mid, v in out.items()
        }


class ReactionService:
    """One reaction per user per message: add, replace or remove."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def toggle(self, message_id: int, user: User, emoji: str) -> str | None:
        """The same emoji again removes it; another one replaces it. Returns the user's reaction now (or None)."""
        emoji = (emoji or "").strip()
        if not is_single_emoji(emoji):
            raise ValidationError("אפשר להגיב רק עם אימוג׳י אחד")
        msg = self.db.execute("SELECT deleted FROM messages WHERE id = ?", (message_id,)).fetchone()
        if msg is None or msg["deleted"]:
            raise ValidationError("ההודעה נמחקה")
        current = self.db.execute(
            "SELECT emoji FROM message_reactions WHERE message_id = ? AND user_id = ?", (message_id, user.id)
        ).fetchone()
        if current and current["emoji"] == emoji:
            self.db.execute("DELETE FROM message_reactions WHERE message_id = ? AND user_id = ?", (message_id, user.id))
            result = None
        else:
            self.db.execute(
                "INSERT INTO message_reactions (message_id, user_id, emoji) VALUES (?, ?, ?) "
                "ON CONFLICT (message_id, user_id) DO UPDATE SET emoji = excluded.emoji",
                (message_id, user.id, emoji),
            )
            result = emoji
        touch_message(self.db, message_id)
        self.db.commit()
        return result

    def who(self, message_id: int) -> list[dict]:
        """Who reacted with what, by name."""
        rows = self.db.execute(
            "SELECT u.name, r.emoji FROM message_reactions r JOIN users u ON u.id = r.user_id "
            "WHERE r.message_id = ? ORDER BY u.name",
            (message_id,),
        )
        return [{"name": r["name"], "emoji": r["emoji"]} for r in rows]


class ReadReceiptService:
    """Blue ticks: who read which message.

    "Read" means the chat was open on the user's screen after the message arrived.
    The sender sees how many read it, and in the message info also who and when. In a group, the blue tick shows only when
    all course members have read it.
    """

    def __init__(self, db: sqlite3.Connection):
        self.db = db

    def mark_read(self, course_id: int, user: User, up_to_id: int) -> int:
        """Mark as read every message in the course up to up_to_id, except the user's own. Returns how many were new."""
        cur = self.db.execute(
            "INSERT OR IGNORE INTO message_reads (message_id, user_id, read_at) "
            "SELECT id, ?, ? FROM messages WHERE course_id = ? AND id <= ? AND sender_id != ? AND deleted = 0",
            (user.id, time.time(), course_id, up_to_id, user.id),
        )
        self.db.commit()
        return cur.rowcount

    def unread_count(self, course_id: int, user: User) -> int:
        """How many messages from others in the course the user hasn't seen yet. For the red dot on the chat tab."""
        return self.db.execute(
            "SELECT COUNT(*) FROM messages m WHERE m.course_id = ? AND m.sender_id != ? AND m.deleted = 0 "
            "AND NOT EXISTS (SELECT 1 FROM message_reads r WHERE r.message_id = m.id AND r.user_id = ?)",
            (course_id, user.id, user.id),
        ).fetchone()[0]

    def audience(self, course_id: int, sender_id: int) -> int:
        """How many course members can read the message (everyone except the sender)."""
        return self.db.execute(
            "SELECT COUNT(*) FROM enrollments WHERE course_id = ? AND user_id != ?", (course_id, sender_id)
        ).fetchone()[0]

    def receipts_for(self, course_id: int, viewer: User, limit: int = 100) -> dict:
        """For each of the viewer's recent messages: how many course members read it."""
        rows = self.db.execute(
            "SELECT m.id, COUNT(e.user_id) AS readers FROM messages m "
            "LEFT JOIN message_reads r ON r.message_id = m.id "
            "LEFT JOIN enrollments e ON e.user_id = r.user_id AND e.course_id = m.course_id "
            "WHERE m.course_id = ? AND m.sender_id = ? AND m.deleted = 0 "
            "GROUP BY m.id ORDER BY m.id DESC LIMIT ?",
            (course_id, viewer.id, limit),
        )
        return {
            "audience": self.audience(course_id, viewer.id),
            "read": {r["id"]: r["readers"] for r in rows},
        }

    def info(self, message_id: int, viewer: User) -> dict:
        """Message info: only the sender sees who read it."""
        row = self.db.execute("SELECT course_id, sender_id, deleted FROM messages WHERE id = ?", (message_id,)).fetchone()
        if row is None or row["deleted"]:
            raise NotFound("ההודעה לא נמצאה")
        if row["sender_id"] != viewer.id:
            raise Forbidden("רק מי ששלח את ההודעה רואה מי קרא אותה")
        readers = self.db.execute(
            "SELECT u.name, r.read_at FROM message_reads r JOIN users u ON u.id = r.user_id "
            "JOIN enrollments e ON e.user_id = r.user_id AND e.course_id = ? "
            "WHERE r.message_id = ? ORDER BY r.read_at DESC",
            (row["course_id"], message_id),
        ).fetchall()
        audience = self.audience(row["course_id"], viewer.id)
        return {
            "read_by": [{"name": r["name"], "read_at": r["read_at"]} for r in readers],
            "unread": max(0, audience - len(readers)),
            "audience": audience,
        }
