"""The course list and the course page."""
import time

from flask import Blueprint, current_app, render_template

from ..db import get_db
from ..security import current_user, login_required
from ..services.assignments import AssignmentService
from ..services.content import ContentService, FileStore
from ..services.chat import ChatService, ReadReceiptService
from ..services.courses import CourseService, EnrollmentService
from ..services.polls import PollService
from ..services.recordings import RecordingService

bp = Blueprint("courses", __name__)


@bp.get("/")
@login_required
def index():
    """The courses the user takes part in, with each course's lecturers."""
    db = get_db()
    enrollments = EnrollmentService(db)
    courses = enrollments.courses_for(current_user())
    lecturers = {c.id: enrollments.members(c.id, "lecturer") for c in courses}
    return render_template("courses/index.html", courses=courses, lecturers=lecturers)


@bp.get("/courses/<int:course_id>")
@login_required
def show(course_id: int):
    """The course page. Each tab (content, assignments, attendance, recordings, chat) gets its own data."""
    db = get_db()
    course = CourseService(db).get(course_id)
    enrollments = EnrollmentService(db)
    role = enrollments.require_member(course_id, current_user())
    files = FileStore(current_app.config["UPLOAD_DIR"])
    return render_template(
        "courses/show.html",
        **_attendance_context(course_id, role),
        **_chat_context(course_id),
        **_assignments_context(course_id, role, files),
        recordings=RecordingService(db, files).list(
            course_id, include_drafts=role in ("admin", "lecturer")  # drafts only for the lecturer and the admin
        ),
        grades=_grades_context(course_id, role),
        now=time.time(),
        course=course,
        role=role,
        can_manage=role in ("admin", "lecturer"),
        lecturers=enrollments.members(course_id, "lecturer"),
        blocks=ContentService(db, files).list(course_id),
    )


def _attendance_context(course_id: int, role: str) -> dict:
    """The attendance tab, and for a student also their attendance history."""
    from .attendance import build_appeals, section_context

    context = {"attendance": section_context(course_id, role)}
    if role == "student":
        context["attendance_history"] = build_appeals(get_db()).history(course_id, current_user().id)
    return context


def _chat_context(course_id: int) -> dict:
    """The chat card: the last message and the unread count."""
    db = get_db()
    # Only the last message, for the card that leads to the chat. It goes through the same anonymous-sender masking
    last = ChatService(db, poll_reader=PollService(db)).list_messages(course_id, current_user(), limit=1)
    return {
        "chat_enabled": True,
        "chat_preview": last[0] if last else None,
        "chat_unread": ReadReceiptService(db).unread_count(course_id, current_user()),
    }


def _assignments_context(course_id: int, role: str, files: FileStore) -> dict:
    """The assignments tab: a student sees their own submissions, a lecturer sees submission counts."""
    db = get_db()
    assignments = AssignmentService(db, files)
    context = {"assignments": assignments.list(course_id)}
    if role == "student":
        context["my_submissions"] = assignments.my_submissions(course_id, current_user().id)
        context["my_zeros"] = assignments.my_zeros(course_id, current_user().id)
    else:
        context["assignment_counts"] = assignments.counts(course_id)
        context["student_count"] = len(EnrollmentService(db).members(course_id, "student"))
    return context


def _grades_context(course_id: int, role: str) -> dict:
    from .grades import section_context

    return section_context(course_id, role)
