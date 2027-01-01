"""The timetable: each user's own day, week and month, and the fixed hours of the courses. An admin writes those. A lecturer
uses the same page, but there every change is a request that waits for an admin."""
from io import BytesIO

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, send_file, url_for

from ..db import get_db
from ..errors import NotFound, ValidationError
from ..security import current_user, login_required, role_required
from ..services.assignments import AssignmentService
from ..services.calendar_export import CalendarExport, as_file
from ..services.calendar_import import MAX_BYTES, CalendarImport, fetch
from ..services.content import FileStore
from ..services.courses import CourseService, EnrollmentService
from ..services.meeting_requests import MeetingRequests
from ..services.timetable import DAYS, KINDS, Meetings, Timetable

bp = Blueprint("timetable", __name__)


def _meetings() -> Meetings:
    return Meetings(get_db())


def _requests() -> MeetingRequests:
    return MeetingRequests(get_db())


@bp.app_context_processor
def hours_badge():
    """How many requests about hours wait for the admins, for the number in the menu."""
    user = current_user()
    return {"hours_badge": _requests().count()} if user and user.is_admin else {}


def _assignments() -> AssignmentService:
    return AssignmentService(get_db(), FileStore(current_app.config["UPLOAD_DIR"]))


def _form(*names: str) -> dict:
    """These fields of the form, and the ones that every meeting has."""
    return {name: request.form.get(name, "") for name in ("weekday", "starts", "ends", "place", *names)}


def _back():
    """Back to the same page that the form was sent from."""
    return redirect(url_for("timetable.show", view=request.form.get("view") or None, day=request.form.get("day") or None))


def _hours_page(course_id: int):
    return redirect(url_for("timetable.course_hours", course_id=course_id))


# ---------- my week ----------
@bp.get("/timetable")
@login_required
def show():
    """The signed-in user's timetable. ?view= is day, week or month, and ?day= is any day that should be on the page."""
    db, user = get_db(), current_user()
    assignments = _assignments()
    timetable = Timetable(db, assignments)
    build = {"day": timetable.day, "month": timetable.month}.get(request.args.get("view"), timetable.week)
    page = build(user, request.args.get("day"))
    # Who manages courses and sees an empty page gets links to the pages where the hours are written
    to_fill = EnrollmentService(db).courses_for(user)[:6] if page.is_empty and user.role != "student" else []
    return render_template("timetable/show.html", page=page, days=DAYS, to_fill=to_fill, now=assignments.clock())


@bp.post("/timetable/meetings")
@login_required
def add_own():
    """Add something to my own timetable. Only I see it."""
    meeting = _meetings().add_own(current_user(), **_form("title", "repeat", "on", "until"))
    flash(f"״{meeting.title}״ נוסף למערכת שלך", "success")
    return _back()


@bp.post("/meetings/<int:meeting_id>/hide")
@login_required
def hide(meeting_id: int):
    """Hide hours of a course from my timetable (a group that isn't mine), or show them again."""
    hidden = request.form.get("hidden") == "1"
    _meetings().set_hidden(current_user(), meeting_id, hidden)
    flash("הוסתר מהמערכת שלך. אפשר להחזיר למטה בעמוד" if hidden else "חזר למערכת שלך", "success")
    return _back()


# ---------- other calendars ----------
def _export() -> CalendarExport:
    return CalendarExport(get_db(), _assignments())


def _ics(data: bytes, download: str = ""):
    """An iPhone that opens it offers to add what is inside to its calendar."""
    response = send_file(BytesIO(data), mimetype="text/calendar", as_attachment=bool(download), download_name=download or "event.ics")
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.get("/timetable/calendars")
@login_required
def calendars():
    """Taking the timetable to Google Calendar or the iPhone, and bringing events from there."""
    token = _export().token(current_user())
    link = ""
    if token:
        path = url_for("timetable.feed", token=token)
        link = (current_app.config["PUBLIC_URL"] or request.host_url.rstrip("/")).split("://", 1)[1] + path
    return render_template("timetable/calendars.html", link=link, imported=CalendarImport(get_db()).count(current_user()))


@bp.post("/timetable/calendars/link")
@login_required
def calendar_link():
    """Make a personal link (also in place of an earlier one), or close it."""
    if request.form.get("close"):
        _export().close(current_user())
        flash("הקישור נסגר. יומנים שהשתמשו בו לא יתעדכנו יותר", "success")
    else:
        _export().new_token(current_user())
        flash("הקישור מוכן", "success")
    return redirect(url_for("timetable.calendars"))


@bp.get("/calendar/<token>.ics")
def feed(token: str):
    """What another calendar reads, again and again. It isn't signed in, and the secret link is what lets it in."""
    try:
        user = _export().user_of(token)
    except NotFound:
        abort(404)
    return _ics(_export().everything(user))


@bp.get("/timetable/mine.ics")
@login_required
def download():
    return _ics(_export().everything(current_user()), "moodleplus.ics")


@bp.get("/timetable/event/<kind>/<int:item_id>.ics")
@login_required
def event(kind: str, item_id: int):
    """One event, as a file, or with ?to=google in Google Calendar."""
    found = _export().one(current_user(), kind, item_id)
    if request.args.get("to") == "google":
        return redirect(found.google_link())
    return _ics(as_file([found]))


@bp.post("/timetable/calendars/import")
@login_required
def import_calendar():
    """Events from a file, or from the link of another calendar."""
    request.max_content_length = MAX_BYTES + 10_000
    upload, link = request.files.get("file"), request.form.get("link", "")
    if upload and upload.filename:
        data = upload.stream.read(MAX_BYTES + 1)
    elif link.strip():
        data = fetch(link)
    else:
        raise ValidationError("צריך לבחור קובץ או להדביק קישור")
    added = CalendarImport(get_db()).add(current_user(), data)
    text = {0: "לא נמצאו אירועים חדשים מהיום והלאה", 1: "אירוע אחד נוסף למערכת שלך"}.get(added, f"{added} אירועים נוספו למערכת שלך")
    flash(text, "success")
    return redirect(url_for("timetable.calendars"))


@bp.post("/timetable/calendars/clear")
@login_required
def clear_imported():
    CalendarImport(get_db()).clear(current_user())
    flash("כל מה שיובא הוסר", "success")
    return redirect(url_for("timetable.calendars"))


# ---------- the hours of a course ----------
SENT = "הבקשה נשלחה. השעות ישתנו אחרי שמנהל המערכת יאשר"


@bp.get("/courses/<int:course_id>/meetings")
@login_required
def course_hours(course_id: int):
    """The fixed hours of a course: an admin writes them here, and a lecturer asks for changes."""
    EnrollmentService(get_db()).require_manager(course_id, current_user())
    return render_template("timetable/course.html", course=CourseService(get_db()).get(course_id),
                           meetings=_meetings().of_course(course_id), requests=_requests().of_course(course_id),
                           days=DAYS, kinds=KINDS)


@bp.post("/courses/<int:course_id>/meetings")
@login_required
def add_to_course(course_id: int):
    if current_user().is_admin:
        CourseService(get_db()).get(course_id)
        _meetings().add_to_course(course_id, **_form("kind"))
        flash("השעות נוספו. הן מופיעות עכשיו במערכת של כל מי שבקורס", "success")
    else:
        _requests().ask(course_id, current_user(), "add", **_form("kind"))
        flash(SENT, "success")
    return _hours_page(course_id)


# ---------- one meeting: of a course, or my own ----------
def _asks(meeting) -> bool:
    """Is this a lecturer with hours of a course? Then it is only a request, and MeetingRequests checks who it is."""
    return not meeting.is_own and not current_user().is_admin


@bp.post("/meetings/<int:meeting_id>")
@login_required
def edit(meeting_id: int):
    meeting = _meetings().get(meeting_id)
    if _asks(meeting):
        _requests().ask(meeting.course_id, current_user(), "change", meeting_id, **_form("kind"))
        flash(SENT, "success")
        return _hours_page(meeting.course_id)
    _meetings().editable(meeting_id, current_user())
    _meetings().update(meeting_id, **_form("kind", "title", "repeat", "on", "until"))
    flash("השינויים נשמרו", "success")
    return _back() if meeting.is_own else _hours_page(meeting.course_id)


@bp.post("/meetings/<int:meeting_id>/delete")
@login_required
def delete(meeting_id: int):
    meeting = _meetings().get(meeting_id)
    if _asks(meeting):
        _requests().ask(meeting.course_id, current_user(), "delete", meeting_id)
        flash(SENT, "success")
        return _hours_page(meeting.course_id)
    _meetings().editable(meeting_id, current_user())
    _meetings().delete(meeting_id)
    flash("נמחק", "success")
    return _back() if meeting.is_own else _hours_page(meeting.course_id)


@bp.post("/meeting-requests/<int:request_id>/remove")
@login_required
def remove_request(request_id: int):
    """The lecturer takes a request back, or removes one that was rejected."""
    course_id = _requests().get(request_id).course_id
    EnrollmentService(get_db()).require_manager(course_id, current_user())
    _requests().remove(request_id)
    flash("הבקשה הוסרה", "success")
    return _hours_page(course_id)


# ---------- what waits for the admins ----------
@bp.get("/admin/hours")
@role_required("admin")
def inbox():
    return render_template("timetable/requests.html", requests=_requests().pending(), days=DAYS, kinds=KINDS)


@bp.post("/admin/hours/<int:request_id>/approve")
@role_required("admin")
def approve(request_id: int):
    """Approve as it is, or with the corrections of the edit window."""
    _requests().approve(request_id, **(_form("kind") if request.form.get("edited") else {}))
    flash("אושר. השינוי מופיע עכשיו במערכת של כל מי שבקורס", "success")
    return redirect(url_for("timetable.inbox"))


@bp.post("/admin/hours/<int:request_id>/reject")
@role_required("admin")
def reject(request_id: int):
    _requests().reject(request_id, request.form.get("answer", ""))
    flash("הבקשה נדחתה. המרצה יראה את זה בעמוד השעות של הקורס", "success")
    return redirect(url_for("timetable.inbox"))
