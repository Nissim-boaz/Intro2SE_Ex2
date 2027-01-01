"""The chat API. The browser polls every 2.5 seconds."""
import time

from flask import Blueprint, current_app, jsonify, render_template, request, send_file
from werkzeug.exceptions import RequestEntityTooLarge

from ..db import get_db
from ..errors import Forbidden, NotFound, ValidationError
from ..security import current_user, login_required
from ..services import chat_files
from ..services.chat import ChatService, ReactionService, ReadReceiptService
from ..services.chat_themes import BUBBLES, WALLPAPERS, ChatThemeService
from ..services.content import FileStore
from ..services.courses import CourseService, EnrollmentService
from ..services.polls import PollService

bp = Blueprint("chat", __name__, url_prefix="/api")
# The page itself (not API) lives in a separate blueprint without the /api prefix, and is registered with bp
page_bp = Blueprint("chat_page", __name__)

# A small overlap between requests, so a message written exactly during a request isn't missed.
# The browser drops duplicates by id.
OVERLAP_SECONDS = 1.0


def _store() -> FileStore:
    return FileStore(current_app.config["UPLOAD_DIR"])


def _chat() -> ChatService:
    db = get_db()
    return ChatService(db, poll_reader=PollService(db), files=chat_files.ChatFiles(db, _store()))


def _themes() -> ChatThemeService:
    return ChatThemeService(get_db(), _store())


def _require_member_of_message(message_id: int):
    """The message's row, after checking the user is a member of its course."""
    row = _chat().get_row(message_id)
    EnrollmentService(get_db()).require_member(row["course_id"], current_user())
    return row


def _require_member(course_id: int) -> None:
    EnrollmentService(get_db()).require_member(course_id, current_user())


@page_bp.get("/courses/<int:course_id>/chat")
@login_required
def page(course_id: int):
    """The full-screen chat. The course page only shows a card that leads here."""
    db = get_db()
    enrollments = EnrollmentService(db)
    role = enrollments.require_member(course_id, current_user())
    return render_template(
        "chat/page.html",
        course=CourseService(db).get(course_id),
        role=role,
        can_manage=role in ("admin", "lecturer"),
        members=len(enrollments.members(course_id)),
        locked=ChatService(db).is_locked(course_id),
        can_pin=role in ("lecturer", "admin"),  # the course's lecturer and the admins pin
        theme=_themes().get(current_user(), course_id),
        embed=request.args.get("embed") == "1",  # loaded inside the course page, which slides it in
        wallpapers=WALLPAPERS,
        bubbles=BUBBLES,
        file_rules=chat_files,
    )


@bp.get("/courses/<int:course_id>/chat")
@login_required
def messages(course_id: int):
    """New messages since `since`, plus the read ticks, the lock and the pinned messages.
    With `from_id`: older messages from that id on, to jump to a search result."""
    _require_member(course_id)
    since = request.args.get("since", type=float)
    from_id = request.args.get("from_id", type=int)
    now = time.time()
    if from_id is not None:
        items = _chat().list_messages(course_id, current_user(), from_id=from_id, limit=2000)
        return jsonify(ok=True, messages=items)
    items = _chat().list_messages(course_id, current_user(), since=since)
    # The ticks change even when the message itself didn't, so they are sent with every request
    receipts = ReadReceiptService(get_db()).receipts_for(course_id, current_user())
    locked = _chat().is_locked(course_id)
    pinned = _chat().pinned(course_id, current_user())  # small (up to 3), sent every time so the bar updates for everyone
    return jsonify(ok=True, now=now - OVERLAP_SECONDS, messages=items, receipts=receipts, locked=locked,
                   pinned=pinned)


@bp.post("/messages/<int:message_id>/pin")
@login_required
def pin(message_id: int):
    """Pin or unpin: the course's lecturer and the admins. Not students."""
    row = _require_member_of_message(message_id)
    if EnrollmentService(get_db()).role_in(row["course_id"], current_user()) not in ("lecturer", "admin"):
        raise Forbidden("רק המרצה של הקורס או מנהל המערכת יכולים לנעוץ הודעות")
    pinned = bool((request.get_json(silent=True) or {}).get("pinned"))
    replaced = _chat().set_pinned(message_id, pinned)
    return jsonify(ok=True, pinned=pinned, replaced=replaced)


@bp.get("/courses/<int:course_id>/chat/search")
@login_required
def search(course_id: int):
    _require_member(course_id)
    return jsonify(ok=True, results=_chat().search(course_id, current_user(), request.args.get("q", "")))


@bp.post("/courses/<int:course_id>/chat/lock")
@login_required
def lock(course_id: int):
    """Mute or unmute the students: only the course's lecturer or an admin."""
    EnrollmentService(get_db()).require_manager(course_id, current_user())
    locked = bool((request.get_json(silent=True) or {}).get("locked"))
    _chat().set_locked(course_id, locked)
    return jsonify(ok=True, locked=locked)


@bp.post("/courses/<int:course_id>/chat/read")
@login_required
def mark_read(course_id: int):
    """The user has read everything up to message `up_to`."""
    _require_member(course_id)
    try:
        up_to = int((request.get_json(silent=True) or {}).get("up_to", 0))
    except (TypeError, ValueError):
        raise ValidationError("מזהה הודעה לא תקין")
    ReadReceiptService(get_db()).mark_read(course_id, current_user(), up_to)
    return jsonify(ok=True)


@bp.delete("/messages/<int:message_id>")
@login_required
def delete(message_id: int):
    _require_member_of_message(message_id)
    _chat().delete(message_id, current_user())
    return jsonify(ok=True)


@bp.get("/messages/<int:message_id>/info")
@login_required
def info(message_id: int):
    """Who has read the message and who hasn't yet."""
    _require_member_of_message(message_id)
    return jsonify(ok=True, **ReadReceiptService(get_db()).info(message_id, current_user()))


@bp.post("/courses/<int:course_id>/chat")
@login_required
def send(course_id: int):
    """Send a message: body, reply_to (a message id, optional) and anonymous, as JSON.
    With pictures, videos or documents it is a form with the same fields and "files"."""
    _require_member(course_id)
    request.max_content_length = chat_files.MAX_UPLOAD
    try:
        uploads = request.files.getlist("files")
    except RequestEntityTooLarge:
        raise ValidationError(chat_files.TOO_MUCH)
    body = (request.get_json(silent=True) or {}) if request.is_json else request.form
    reply_to = body.get("reply_to")
    try:
        reply_to = int(reply_to) if reply_to else None
    except (TypeError, ValueError):
        raise ValidationError("ההודעה שמגיבים אליה לא נמצאה")
    message_id = _chat().send(
        course_id, current_user(), body.get("body", ""), reply_to_id=reply_to, anonymous=bool(body.get("anonymous")),
        uploads=uploads,
    )
    return jsonify(ok=True, id=message_id)


@bp.get("/messages/<int:message_id>/files/<int:file_id>")
@login_required
def file(message_id: int, file_id: int):
    """A picture, a video or a document from a message, only for members of the course. A video is sent in the parts
    that the browser asks for."""
    _require_member_of_message(message_id)
    chat_file = chat_files.ChatFiles(get_db(), _store()).get(message_id, file_id)
    return _private_file(chat_file.path, chat_file.name, as_attachment=not chat_file.opens_in_browser)


@bp.get("/messages/<int:message_id>/files/<int:file_id>/poster")
@login_required
def poster(message_id: int, file_id: int):
    """The cover picture of a video."""
    _require_member_of_message(message_id)
    chat_file = chat_files.ChatFiles(get_db(), _store()).get(message_id, file_id)
    if not chat_file.is_video:
        raise NotFound("הקובץ לא נמצא")
    return _private_file(chat_file.poster, "poster.jpg")


def _private_file(path: str, name: str, as_attachment: bool = False):
    response = send_file(_store().path(path), download_name=name, as_attachment=as_attachment)
    response.headers["Cache-Control"] = "private, max-age=86400"
    response.headers["X-Content-Type-Options"] = "nosniff"  # a file is only what its ending says, never a web page
    return response


@bp.post("/messages/<int:message_id>/reactions")
@login_required
def react(message_id: int):
    """Add or remove the user's reaction (one per user per message)."""
    _require_member_of_message(message_id)
    emoji = (request.get_json(silent=True) or {}).get("emoji", "")
    mine = ReactionService(get_db()).toggle(message_id, current_user(), emoji)
    return jsonify(ok=True, mine=mine)


@bp.get("/messages/<int:message_id>/reactions")
@login_required
def who_reacted(message_id: int):
    _require_member_of_message(message_id)
    return jsonify(ok=True, reactions=ReactionService(get_db()).who(message_id))


# ---------- stars ----------
@bp.post("/messages/<int:message_id>/star")
@login_required
def star(message_id: int):
    """Star or unstar a message. Stars are personal: only the user sees them."""
    _require_member_of_message(message_id)
    starred = bool((request.get_json(silent=True) or {}).get("starred"))
    _chat().set_star(message_id, current_user(), starred)
    return jsonify(ok=True, starred=starred)


@bp.get("/courses/<int:course_id>/chat/starred")
@login_required
def starred(course_id: int):
    _require_member(course_id)
    return jsonify(ok=True, results=_chat().starred(course_id, current_user()))


# ---------- personal look: wallpaper and the colour of my own messages ----------
def _theme_json(theme, course_id: int) -> dict:
    """The theme as the browser needs it. ?v= changes with each new image, so the browser doesn't show an old one."""
    return {"wallpaper": theme.wallpaper, "bubble": theme.bubble, "custom_here": theme.custom_here,
            "image_url": f"/api/courses/{course_id}/chat/wallpaper?v={theme.image_version}" if theme.image_path else ""}


@bp.post("/courses/<int:course_id>/chat/theme")
@login_required
def save_theme(course_id: int):
    """Save or reset the look. JSON, or multipart when an image is uploaded.
    scope: "here" (only this chat) or "all" (all my chats)."""
    _require_member(course_id)
    data = request.get_json(silent=True) if request.is_json else request.form
    everywhere = (data.get("scope") or "here") == "all"
    if data.get("reset"):
        theme = _themes().reset(current_user(), course_id, everywhere)
    else:
        upload = request.files.get("image")
        theme = _themes().save(current_user(), course_id, everywhere,
                               wallpaper=data.get("wallpaper") or None, bubble=data.get("bubble") or None,
                               image_name=upload.filename if upload else "", image=upload)
    return jsonify(ok=True, **_theme_json(theme, course_id))


@bp.get("/courses/<int:course_id>/chat/wallpaper")
@login_required
def wallpaper(course_id: int):
    """The signed-in user's wallpaper image. Each user gets only their own."""
    _require_member(course_id)
    path = _themes().image_file(current_user(), course_id)
    if path is None or not path.exists():
        raise NotFound("אין תמונת רקע")
    response = send_file(path, max_age=60 * 60 * 24 * 30)
    response.headers["Cache-Control"] = "private, max-age=2592000"
    return response


@bp.get("/courses/<int:course_id>/chat/unread")
@login_required
def unread(course_id: int):
    """For the red dot on the chat tab, when coming back from the chat without reloading the course page."""
    _require_member(course_id)
    return jsonify(ok=True, unread=ReadReceiptService(get_db()).unread_count(course_id, current_user()))
