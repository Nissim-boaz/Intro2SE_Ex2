"""Recordings: upload (lecturer), and watching with a summary and chapters (course members)."""
from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, send_file, url_for

from ..db import get_db
from ..errors import Forbidden
from ..security import current_user, login_required
from ..services.content import FileStore
from ..services.courses import CourseService, EnrollmentService
from ..services.llm import FEEDBACK_CATEGORIES
from ..services.recording_uploads import PIECE_BYTES, RecordingUploads
from ..services.recordings import RecordingService

bp = Blueprint("recordings", __name__)


def _service() -> RecordingService:
    return RecordingService(get_db(), FileStore(current_app.config["UPLOAD_DIR"]))


def _enqueue(recording_id: int) -> None:
    """Queue the recording for transcription and summary (there is no runner in tests)."""
    runner = current_app.extensions.get("recording_runner")
    if runner:
        runner.enqueue(recording_id)


def _back(course_id: int):
    """Back to the recordings tab of the course page."""
    return redirect(url_for("courses.show", course_id=course_id) + "#recordings")


@bp.post("/courses/<int:course_id>/recordings")
@login_required
def upload(course_id: int):
    """Save the uploaded file as a draft and queue it for processing."""
    EnrollmentService(get_db()).require_manager(course_id, current_user())
    file = request.files.get("file")
    rec = _service().create(
        course_id, request.form.get("title", ""), file.filename if file else "", file.mimetype if file else "", file,
        uploaded_by=current_user().id,
    )
    _enqueue(rec.id)
    flash("ההקלטה הועלתה כטיוטה. אחרי התמלול והסיכום תוכל לעבור עליה ולפרסם לסטודנטים", "success")
    return redirect(url_for("recordings.show", recording_id=rec.id))


# ---------- upload in pieces (what the page uses; the form above is for a browser without JavaScript) ----------
def _uploads() -> RecordingUploads:
    return RecordingUploads(get_db(), FileStore(current_app.config["UPLOAD_DIR"]), current_app.config["MAX_RECORDING_BYTES"])


@bp.post("/api/courses/<int:course_id>/recording-uploads")
@login_required
def start_upload(course_id: int):
    """Open an upload, or find the one this user started for the same file, and say from which byte to send."""
    EnrollmentService(get_db()).require_manager(course_id, current_user())
    data = request.get_json(silent=True) or {}
    up = _uploads().start(course_id, current_user().id, str(data.get("title", "")), str(data.get("filename", "")),
                          str(data.get("mime", "")), data.get("size"), str(data.get("modified", "")))
    return jsonify(ok=True, token=up.token, received=up.received, piece=PIECE_BYTES)


@bp.get("/api/recording-uploads/<token>")
@login_required
def upload_state(token: str):
    """How much of the file has arrived. The page asks this after a dropped connection."""
    return jsonify(ok=True, received=_uploads().get(token, current_user().id).received)


@bp.put("/api/recording-uploads/<token>")
@login_required
def upload_piece(token: str):
    """One piece of the file, as the raw request body. `at` is its place in the file."""
    received = _uploads().write(token, current_user().id, request.args.get("at", type=int),
                                request.content_length, request.stream)
    return jsonify(ok=True, received=received)


@bp.post("/api/recording-uploads/<token>/finish")
@login_required
def finish_upload(token: str):
    """All the pieces arrived: create the recording and queue it for processing."""
    uploads = _uploads()
    up = uploads.get(token, current_user().id)
    EnrollmentService(get_db()).require_manager(up.course_id, current_user())
    rec, is_new = uploads.finish(token, current_user().id, _service())
    if is_new:
        _enqueue(rec.id)
        flash("ההקלטה הועלתה כטיוטה. אחרי התמלול והסיכום תוכל לעבור עליה ולפרסם לסטודנטים", "success")
    return jsonify(ok=True, url=url_for("recordings.show", recording_id=rec.id))


@bp.delete("/api/recording-uploads/<token>")
@login_required
def cancel_upload(token: str):
    _uploads().cancel(token, current_user().id)
    return jsonify(ok=True)


def _visible(recording_id: int):
    """The recording, if the viewer may see it: a course member, and a draft only for the lecturer and the admin.
    Returns (service, recording, can_manage)."""
    service = _service()
    rec = service.get(recording_id)
    role = EnrollmentService(get_db()).require_member(rec.course_id, current_user())
    can_manage = role in ("admin", "lecturer")
    return service, service.get_visible(recording_id, can_manage), can_manage


def _managed(recording_id: int):
    """The service and the recording, after checking the user manages its course."""
    service = _service()
    rec = service.get(recording_id)
    EnrollmentService(get_db()).require_manager(rec.course_id, current_user())
    return service, rec


def _owns_feedback(rec) -> bool:
    """The personal teaching feedback belongs only to the lecturer who uploaded the recording
    (see RecordingService.feedback_owner_ok)."""
    return RecordingService.feedback_owner_ok(rec, current_user(), EnrollmentService(get_db()))


@bp.get("/recordings/<int:recording_id>")
@login_required
def show(recording_id: int):
    """The recording page: player, chapters, summary and transcript. The course page only has a card that leads here."""
    service, rec, can_manage = _visible(recording_id)
    return render_template(
        "recordings/show.html",
        rec=rec,
        progress=service.progress(recording_id),
        course=CourseService(get_db()).get(rec.course_id),
        can_manage=can_manage,
        owns_feedback=_owns_feedback(rec),
        feedback_labels=FEEDBACK_CATEGORIES,
        editing=can_manage and request.args.get("edit") == "1" and rec.editable,
    )


@bp.post("/recordings/<int:recording_id>/feedback")
@login_required
def request_feedback(recording_id: int):
    """Ask Gemini for feedback on the lesson (only the uploader)."""
    service = _service()
    rec = service.get(recording_id)
    if not _owns_feedback(rec):
        raise Forbidden("רק המרצה שהעלה את ההקלטה יכול לבקש עליה משוב")
    already_pending = rec.feedback_status == "pending"
    job = service.request_feedback(recording_id)
    runner = current_app.extensions.get("recording_runner")
    if runner and not already_pending:  # a double click doesn't send a second request to Gemini
        runner.enqueue_feedback(recording_id, job)
    return redirect(url_for("recordings.show", recording_id=recording_id) + "#feedback")


@bp.post("/recordings/<int:recording_id>/feedback/cancel")
@login_required
def cancel_feedback(recording_id: int):
    service = _service()
    rec = service.get(recording_id)
    if not _owns_feedback(rec):
        raise Forbidden("רק המרצה שהעלה את ההקלטה יכול לבטל את המשוב")
    service.cancel_feedback(recording_id)
    return redirect(url_for("recordings.show", recording_id=recording_id) + "#feedback")


@bp.get("/api/recordings/<int:recording_id>/feedback-status")
@login_required
def feedback_status(recording_id: int):
    """The page polls here while the feedback is being written."""
    rec = _service().get(recording_id)
    if not _owns_feedback(rec):
        raise Forbidden("רק המרצה שהעלה את ההקלטה רואה את המשוב")
    return jsonify(ok=True, status=rec.feedback_status)


@bp.post("/recordings/<int:recording_id>/edit")
@login_required
def edit(recording_id: int):
    """Save the lecturer's edits: title, summary, key points, chapters and the transcript lines."""
    service, rec = _managed(recording_id)
    form = request.form
    service.update_details(
        recording_id,
        form.get("title", ""),
        form.get("summary", ""),
        form.getlist("key_point"),
        list(zip(form.getlist("chapter_time"), form.getlist("chapter_title"))),
    )
    if rec.transcript:
        service.update_transcript(recording_id, form.getlist("segment"))
    flash("השינויים נשמרו", "success")
    return redirect(url_for("recordings.show", recording_id=recording_id))


@bp.post("/recordings/<int:recording_id>/publish")
@login_required
def publish(recording_id: int):
    """Publish the recording to students, or turn it back into a draft."""
    service, rec = _managed(recording_id)
    published = request.form.get("published") == "1"
    service.set_published(recording_id, published)
    flash("ההקלטה פורסמה לסטודנטים" if published else "ההקלטה הוסתרה מהסטודנטים וחזרה להיות טיוטה", "success")
    return redirect(url_for("recordings.show", recording_id=recording_id))


@bp.get("/recordings/<int:recording_id>/media")
@login_required
def media(recording_id: int):
    """The audio or video file itself, for the player."""
    service, rec, _ = _visible(recording_id)
    # conditional=True allows Range requests, so the player can jump to a chapter
    return send_file(service.files.path(rec.file_path), mimetype=rec.mime, conditional=True)


@bp.get("/api/recordings/<int:recording_id>/status")
@login_required
def status(recording_id: int):
    """The page polls here while the recording is being transcribed and summarized."""
    service, rec, _ = _visible(recording_id)
    return jsonify(ok=True, status=rec.status, label=rec.status_label, progress=service.progress(recording_id))


@bp.post("/recordings/<int:recording_id>/retry")
@login_required
def retry(recording_id: int):
    """Process a recording again after it failed."""
    service, _ = _managed(recording_id)
    service.retry(recording_id)
    _enqueue(recording_id)
    return redirect(url_for("recordings.show", recording_id=recording_id))


@bp.post("/recordings/<int:recording_id>/summary")
@login_required
def rewrite_summary(recording_id: int):
    """Ask for a new summary when the backup model wrote the current one."""
    service, _ = _managed(recording_id)
    service.rewrite_summary(recording_id)
    _enqueue(recording_id)
    return redirect(url_for("recordings.show", recording_id=recording_id))


@bp.post("/recordings/<int:recording_id>/delete")
@login_required
def delete(recording_id: int):
    service, rec = _managed(recording_id)
    service.delete(recording_id)
    flash("ההקלטה נמחקה", "success")
    return _back(rec.course_id)
