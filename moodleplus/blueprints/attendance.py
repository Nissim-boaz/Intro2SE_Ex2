"""Attendance: opening a sample, the lecturer's screen with the sound and the live list, the student's
check-in by sound, and reports."""
import segno
from flask import Blueprint, Response, current_app, flash, jsonify, redirect, render_template, request, url_for

from ..db import get_db
from ..errors import ValidationError
from ..security import current_user, login_required
from ..services.attendance import AttendanceReport, AttendanceService
from ..services.attendance_appeals import AttendanceAppealService
from ..services.courses import CourseService, EnrollmentService
from ..services.tokens import AudioTokenService, TokenClock
from ..services.users import UserService

bp = Blueprint("attendance", __name__)


def build_service(db=None) -> AttendanceService:
    """Build the attendance service. Tests can put a fake clock in app.extensions["token_clock"]."""
    cfg = current_app.config
    clock = current_app.extensions.get("token_clock") or TokenClock(cfg["TOKEN_WINDOW_SECONDS"])
    return AttendanceService(db or get_db(), AudioTokenService(cfg["SECRET_KEY"], clock), clock)


def build_appeals(db=None) -> AttendanceAppealService:
    """Build the service for attendance appeals."""
    db = db or get_db()
    return AttendanceAppealService(db, build_service(db))


def section_context(course_id: int, role: str) -> dict:
    """What the attendance part of the course page needs, both on the first load and in the student's live update."""
    service = build_service()
    sample = service.open_sample_for(course_id)
    lessons = service.lessons(course_id)
    ctx = {
        "open_sample": sample,
        "next_lesson": lessons[0].number if lessons else 1,
        "has_lessons": bool(lessons),
    }
    if role in ("admin", "lecturer"):
        ctx["pending_appeals"] = sum(build_appeals().pending_counts(course_id).values())
    if sample:
        ctx["seconds_left"] = sample.seconds_left(service.clock.now())
        if role == "student":
            ctx["my_record"] = service.record_for(sample.id, current_user().id)
            ctx["attempts_left"] = service.attempts_left(sample.id, current_user().id)
    return ctx


def _manage_sample(sample_id: int):
    """The service and the sample, after checking the user manages the sample's course."""
    service = build_service()
    sample = service.get_sample(sample_id)
    EnrollmentService(get_db()).require_manager(sample.course_id, current_user())
    return service, sample


# ---------- lecturer ----------
@bp.post("/courses/<int:course_id>/attendance/samples")
@login_required
def open_sample(course_id: int):
    """Open a sample for a lesson (default 2 minutes) and go to the projected screen."""
    EnrollmentService(get_db()).require_manager(course_id, current_user())
    try:
        lesson_number = int(request.form.get("lesson_number", ""))
        minutes = float(request.form.get("minutes", "2") or 2)
    except ValueError:
        raise ValidationError("מספר השיעור והמשך צריכים להיות מספרים")
    sample = build_service().open_sample(course_id, lesson_number, int(minutes * 60), current_user())
    return redirect(url_for("attendance.screen", sample_id=sample.id))


def _join_qr_svg(sample_id: int) -> str:
    """A QR code (inline SVG) for the join link.
    It uses PUBLIC_URL, because phones can't reach localhost on the classroom computer.
    """
    path = url_for("attendance.join", sample_id=sample_id)
    public = current_app.config.get("PUBLIC_URL")
    link = public + path if public else url_for("attendance.join", sample_id=sample_id, _external=True)
    return segno.make(link, error="m").svg_inline(scale=1, border=2, omitsize=True, dark="#111", light="#fff")


@bp.get("/attendance/samples/<int:sample_id>/screen")
@login_required
def screen(sample_id: int):
    """The projected screen: timer, sound, QR code and the live list of names."""
    service, sample = _manage_sample(sample_id)
    course = CourseService(get_db()).get(sample.course_id)
    return render_template("attendance/screen.html", sample=sample, course=course, join_qr=_join_qr_svg(sample_id))


@bp.get("/api/attendance/samples/<int:sample_id>/live")
@login_required
def live(sample_id: int):
    """The lecturer's screen polls here every second: the current sound code, the timer, and who has checked in."""
    service, sample = _manage_sample(sample_id)
    now = service.clock.now()
    is_open = sample.is_open(now)
    attendees = service.attendees(sample_id)
    data = {
        "ok": True,
        "open": is_open,
        "seconds_left": sample.seconds_left(now),
        "count": len(attendees),
        "enrolled": len(EnrollmentService(get_db()).members(sample.course_id, "student")),
        "attendees": [{"id": a.student_id, "name": a.name, "manual": a.method == "manual"} for a in attendees],
    }
    if is_open:
        code = service.audio.code(sample_id)
        data.update(
            window=service.clock.window(now),
            audio_symbols=AudioTokenService.symbols(code),
            window_ms=service.clock.window_seconds * 1000,
            window_ms_left=int(service.clock.seconds_left(now) * 1000),
        )
    return jsonify(data)


@bp.post("/attendance/samples/<int:sample_id>/close")
@login_required
def close(sample_id: int):
    """Close the sample early and go to the lesson report."""
    service, sample = _manage_sample(sample_id)
    service.close_sample(sample_id)
    flash(f"דגימה {sample.seq} בשיעור {sample.lesson_number} נסגרה", "success")
    return redirect(url_for("attendance.lesson_report", lesson_id=sample.lesson_id))


@bp.get("/courses/<int:course_id>/attendance")
@login_required
def course_report(course_id: int):
    """The attendance report of the course: opens the latest lesson."""
    EnrollmentService(get_db()).require_manager(course_id, current_user())
    lessons = build_service().lessons(course_id)
    if lessons:
        return redirect(url_for("attendance.lesson_report", lesson_id=lessons[0].id))
    flash("עוד לא נפתחו דגימות בקורס הזה", "success")
    return redirect(url_for("courses.show", course_id=course_id) + "#attendance")


@bp.get("/attendance/lessons/<int:lesson_id>")
@login_required
def lesson_report(lesson_id: int):
    """A lesson's report: a row per student, a column per sample, and the open appeals."""
    service = build_service()
    lesson = service.get_lesson(lesson_id)
    db = get_db()
    EnrollmentService(db).require_manager(lesson.course_id, current_user())
    students = EnrollmentService(db).members(lesson.course_id, "student")
    samples, rows = AttendanceReport(service).build(lesson_id, students)
    return render_template(
        "attendance/report.html",
        course=CourseService(db).get(lesson.course_id),
        lesson=lesson,
        lessons=service.lessons(lesson.course_id),
        samples=samples,
        rows=rows,
        open_sample=service.open_sample_for(lesson.course_id),
        appeals=build_appeals(db).pending_for_lesson(lesson_id),
        appeal_counts=build_appeals(db).pending_counts(lesson.course_id),
    )


@bp.get("/attendance/lessons/<int:lesson_id>.csv")
@login_required
def lesson_csv(lesson_id: int):
    """The lesson report as a CSV that opens in Excel."""
    service = build_service()
    lesson = service.get_lesson(lesson_id)
    db = get_db()
    EnrollmentService(db).require_manager(lesson.course_id, current_user())
    students = EnrollmentService(db).members(lesson.course_id, "student")
    data = AttendanceReport(service).to_csv(lesson, students)
    return Response(
        data,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=attendance_lesson_{lesson.number}.csv"},
    )


@bp.post("/attendance/samples/<int:sample_id>/students/<int:student_id>/mark")
@login_required
def mark_manual(sample_id: int, student_id: int):
    """A manual mark in the report: a student who was in class but whose phone didn't pick up the sound."""
    service, sample = _manage_sample(sample_id)
    if EnrollmentService(get_db()).role_in(sample.course_id, UserService(get_db()).get(student_id)) != "student":
        raise ValidationError("אפשר לסמן רק סטודנטים של הקורס")
    service.mark_manual(sample_id, student_id, current_user())
    return redirect(url_for("attendance.lesson_report", lesson_id=sample.lesson_id, _anchor=f"st-{student_id}"))


@bp.post("/attendance/records/<int:record_id>/delete")
@login_required
def remove_record(record_id: int):
    """Cancel an attendance record (sound or manual)."""
    service = build_service()
    record = service.get_record(record_id)
    service, sample = _manage_sample(record.sample_id)
    service.remove_record(record_id)
    return redirect(url_for("attendance.lesson_report", lesson_id=sample.lesson_id, _anchor=f"st-{record.student_id}"))


@bp.post("/attendance/appeals/<int:appeal_id>/resolve")
@login_required
def resolve_appeal(appeal_id: int):
    """Accept an appeal (the student is marked present) or reject it."""
    appeals = build_appeals()
    EnrollmentService(get_db()).require_manager(appeals.course_of(appeal_id), current_user())
    accept = request.form.get("decision") == "accept"
    appeal = appeals.resolve(appeal_id, current_user(), accept, request.form.get("reply", ""))
    flash(f"הערעור של {appeal.student_name} התקבל, והוא סומן כנוכח" if accept else "הערעור נדחה", "success")
    return redirect(url_for("attendance.lesson_report", lesson_id=appeal.lesson_id))


# ---------- student ----------
@bp.get("/attendance/samples/<int:sample_id>/join")
@login_required
def join(sample_id: int):
    """The link in the QR code on the lecturer's screen. Someone who isn't signed in signs in with Google first
    and comes back here, then goes to the attendance tab of the course page, where the check-in button is.
    The QR only saves looking for the course: checking in still needs the sound code,
    so a photo of the QR taken outside the room is not enough.
    """
    sample = build_service().get_sample(sample_id)
    return redirect(url_for("courses.show", course_id=sample.course_id, _anchor="attendance"))


@bp.get("/api/courses/<int:course_id>/attendance/panel")
@login_required
def student_panel(course_id: int):
    """The student's part of the course page. The page polls here every few seconds, so the button
    shows up as soon as the lecturer opens a sample.
    """
    EnrollmentService(get_db()).require_student(course_id, current_user())
    return render_template("attendance/_student.html", a=section_context(course_id, "student"), course_id=course_id)


@bp.post("/api/attend/<int:sample_id>")
@login_required
def check_in(sample_id: int):
    """The student's phone sends the code it decoded from the sound."""
    service = build_service()
    sample = service.get_sample(sample_id)
    EnrollmentService(get_db()).require_student(sample.course_id, current_user())
    body = request.get_json(silent=True) or {}
    service.check_in(sample_id, current_user(), body.get("audio_code"))
    return jsonify(ok=True)


@bp.post("/attendance/samples/<int:sample_id>/appeal")
@login_required
def appeal(sample_id: int):
    """A student who was marked absent in a closed sample appeals. The lecturer sees it in the lesson report."""
    sample = build_service().get_sample(sample_id)
    EnrollmentService(get_db()).require_student(sample.course_id, current_user())
    build_appeals().appeal(sample_id, current_user(), request.form.get("text", ""))
    flash("הערעור נשלח למרצה", "success")
    return redirect(url_for("courses.show", course_id=sample.course_id) + "#attendance")
