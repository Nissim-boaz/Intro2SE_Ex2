"""Editing the content on the course page (lecturer and admin), and downloading files (course members)."""
from flask import Blueprint, current_app, redirect, request, send_file, url_for

from ..db import get_db
from ..security import current_user, login_required
from ..services.content import ContentService, FileStore
from ..services.courses import EnrollmentService

bp = Blueprint("content", __name__)


def _service() -> ContentService:
    return ContentService(get_db(), FileStore(current_app.config["UPLOAD_DIR"]))


def _back(course_id: int):
    """Back to the content tab of the course page."""
    return redirect(url_for("courses.show", course_id=course_id) + "#content")


def _managed_block(block_id: int):
    """The service and the content block, after checking the user manages the block's course."""
    service = _service()
    block = service.get(block_id)
    EnrollmentService(get_db()).require_manager(block.course_id, current_user())
    return service, block


@bp.post("/courses/<int:course_id>/content")
@login_required
def add(course_id: int):
    """Add a block: text, a link or a file, by the form's `kind`."""
    EnrollmentService(get_db()).require_manager(course_id, current_user())
    form = request.form
    upload = request.files.get("file")
    _service().add(
        course_id,
        form.get("kind", "text"),
        title=form.get("title", ""),
        body=form.get("body", ""),
        url=form.get("url", ""),
        file_name=upload.filename if upload else "",
        file_data=upload.read() if upload and upload.filename else None,
    )
    return _back(course_id)


@bp.post("/content/<int:block_id>/edit")
@login_required
def edit(block_id: int):
    service, block = _managed_block(block_id)
    service.update(block_id, request.form.get("title", ""), request.form.get("body", ""), request.form.get("url", ""))
    return _back(block.course_id)


@bp.post("/content/<int:block_id>/delete")
@login_required
def delete(block_id: int):
    service, block = _managed_block(block_id)
    service.delete(block_id)
    return _back(block.course_id)


@bp.post("/content/<int:block_id>/move")
@login_required
def move(block_id: int):
    """Move a block one place up or down."""
    service, block = _managed_block(block_id)
    service.move(block_id, -1 if request.form.get("dir") == "up" else 1)
    return _back(block.course_id)


@bp.get("/content/<int:block_id>/file")
@login_required
def download(block_id: int):
    """Send a block's file to a course member."""
    service = _service()
    block = service.get(block_id)
    EnrollmentService(get_db()).require_member(block.course_id, current_user())
    # Only safe types open in the browser. Everything else (HTML, for example) downloads as a file
    inline = block.file_name.lower().endswith((".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp"))
    return send_file(service.files.path(block.file_path), download_name=block.file_name, as_attachment=not inline)
