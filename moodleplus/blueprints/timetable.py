"""The calendar: each user's own day, week, month and year, and the fixed hours of the courses. An admin writes those. A lecturer
uses the same pages, but there every change is a request that waits for an admin."""
from io import BytesIO

from flask import Blueprint, abort, current_app, flash, jsonify, make_response, redirect, render_template, request, send_file, url_for

from ..db import get_db
from ..errors import Forbidden, NotFound, ValidationError
from ..security import current_user, login_required, role_required
from ..services.assignments import AssignmentService
from ..services.calendar_export import CalendarExport, as_file
from ..services.calendar_import import MAX_BYTES, CalendarImport, fetch
from ..services.calendar_settings import COLORS, CalendarSettings
from ..services.content import FileStore
from ..services.courses import CourseService, EnrollmentService
from ..services.meeting_requests import MeetingRequests
from ..services.meetings import DAYS, KINDS, REPEATS, Meetings, parse_day, weekday_of
from ..services.timetable import Timetable

bp = Blueprint("timetable", __name__)
VIEWS = ("day", "week", "month", "year", "list")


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


# ---------- what was sent, and the answer ----------
def _sent() -> dict:
    """The fields that came. The calendar's own script sends them as JSON, and the other pages as ordinary forms."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else request.form


def _texts(*names: str) -> dict[str, str]:
    data = _sent()
    return {name: str(data.get(name) or "") for name in names}


def _course_hours() -> dict[str, str]:
    """The fields of hours of a course. The course page has a day of the week in its form, and the calendar has a date."""
    fields = _texts("kind", "weekday", "starts", "ends", "place")
    on = parse_day(_texts("on")["on"])
    return fields | {"weekday": str(weekday_of(on))} if on else fields


def _event() -> dict:
    """The fields of an event of my own."""
    fields = _texts("title", "on", "starts", "ends", "until", "repeat", "repeat_until", "place", "notes")
    return fields | {"repeat": fields["repeat"] or "none", "all_day": _texts("all_day")["all_day"] in ("1", "on", "True")}


def _done(message: str, course_id: int | None = None):
    """After a change. The calendar's script gets what to say and which page to show, and a form goes back to its page."""
    at = _texts("view", "on", "day")
    page = url_for("timetable.show", view=at["view"] or None, day=at["on"] or at["day"] or None)
    if request.is_json:
        return jsonify(ok=True, message=message, url=page)
    flash(message, "success")
    return redirect(url_for("timetable.course_hours", course_id=course_id) if course_id else page)


# ---------- my calendar ----------
def _view() -> str:
    """Which view to show: what was asked for, or the last one on this device. At first it is a day on a phone, because
    seven days are narrow there, and a week on a computer."""
    asked, last = request.args.get("view"), request.cookies.get("calendar_view")  # calendar.js writes the cookie
    if asked in VIEWS:
        return asked
    return last if last in VIEWS else "day" if "Mobi" in request.headers.get("User-Agent", "") else "week"


@bp.get("/timetable")
@login_required
def show():
    """The signed-in user's calendar. ?view= is one of VIEWS, ?day= is any day that should be on the page, and ?q= looks for
    words. With ?part=1 it is the calendar without the site around it, which is enough for moving to another page."""
    db, user, view, words = get_db(), current_user(), _view(), request.args.get("q", "").strip()
    assignments = _assignments()
    timetable = Timetable(db, assignments)
    if view == "list" and words:
        page = timetable.search(user, words)
    else:
        build = {"day": timetable.day, "week": timetable.week, "month": timetable.month, "year": timetable.year, "list": timetable.upcoming}
        page = build[view](user, request.args.get("day"))
    shown, hidden = _meetings().of_user(user)
    calendars = CalendarSettings(db).of_user(user)
    part = request.args.get("part") == "1"
    enrollments = EnrollmentService(db)
    answer = make_response(render_template(
        "timetable/_page.html" if part else "timetable/show.html", page=page, words=words, days=DAYS, kinds=KINDS, repeats=REPEATS,
        colors=COLORS, calendars=calendars, tones={c.key: c.color for c in calendars if c.color},
        no_hours=not any(m.course_id for m in shown + hidden),
        managed=[] if part else [c for c in enrollments.courses_for(user) if enrollments.can_manage(c.id, user)], now=assignments.clock()))
    if part:
        answer.headers["Cache-Control"] = "private, no-store"
    return answer


@bp.post("/timetable/meetings")
@login_required
def add_own():
    """Add an event to my own calendar. Only I see it."""
    return _done(f"״{_meetings().add_own(current_user(), **_event()).title}״ נוסף")


@bp.post("/meetings/<int:meeting_id>/move")
@login_required
def move(meeting_id: int):
    """An event of mine was dragged to another time. The hours of a course are only changed in the form, and not by mistake."""
    if not _meetings().editable(meeting_id, current_user()).is_own:
        raise Forbidden("את השעות של קורס משנים דרך ״עריכה״")
    meeting = _meetings().move(meeting_id, **_texts("was", "on", "starts", "ends"))
    often = {"none": "", "week": " בכל השבועות"}.get(meeting.repeat, " בכל הפעמים")
    return _done(f"״{meeting.title}״ הוזז{often}")


@bp.post("/meetings/<int:meeting_id>/hide")
@login_required
def hide(meeting_id: int):
    """Hide hours of a course from my calendar (a group that isn't mine), or show them again."""
    hidden = _texts("hidden")["hidden"] == "1"
    _meetings().set_hidden(current_user(), meeting_id, hidden)
    return _done("הוסתר אצלך. אפשר להחזיר ב״יומנים״" if hidden else "חזר ליומן שלך")


@bp.post("/timetable/calendars/settings")
@login_required
def calendar_settings():
    """Show or hide one of my calendars, or choose its colour. Nobody else sees a difference."""
    settings, user, data = CalendarSettings(get_db()), current_user(), _sent()
    calendar = str(data.get("calendar") or "")
    if "shown" in data:
        settings.show(user, calendar, bool(data["shown"]))
    if "color" in data:
        settings.paint(user, calendar, str(data["color"] or ""))
    return jsonify(ok=True)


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
    """Taking the calendar to Google Calendar or the iPhone, and bringing events from there."""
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
    text = {0: "לא נמצאו אירועים חדשים מהיום והלאה", 1: "אירוע אחד נוסף ליומן שלך"}.get(added, f"{added} אירועים נוספו ליומן שלך")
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
        _meetings().add_to_course(course_id, **_course_hours())
        return _done("השעות נוספו. הן מופיעות עכשיו אצל כל מי שבקורס", course_id)
    _requests().ask(course_id, current_user(), "add", **_course_hours())
    return _done(SENT, course_id)


# ---------- changing one: of a course, or my own ----------
def _asks(meeting) -> bool:
    """Is this a lecturer with hours of a course? Then it is only a request, and MeetingRequests checks who it is."""
    return not meeting.is_own and not current_user().is_admin


@bp.post("/meetings/<int:meeting_id>")
@login_required
def edit(meeting_id: int):
    meeting = _meetings().get(meeting_id)
    if _asks(meeting):
        _requests().ask(meeting.course_id, current_user(), "change", meeting_id, **_course_hours())
        return _done(SENT, meeting.course_id)
    _meetings().editable(meeting_id, current_user())
    if meeting.is_own:
        _meetings().update_own(meeting_id, **_event())
    else:
        _meetings().update_hours(meeting_id, **_course_hours())
    return _done("השינויים נשמרו", meeting.course_id)


@bp.post("/meetings/<int:meeting_id>/delete")
@login_required
def delete(meeting_id: int):
    meeting = _meetings().get(meeting_id)
    if _asks(meeting):
        _requests().ask(meeting.course_id, current_user(), "delete", meeting_id)
        return _done(SENT, meeting.course_id)
    _meetings().editable(meeting_id, current_user())
    _meetings().delete(meeting_id)
    return _done(f"״{meeting.title}״ נמחק" if meeting.is_own else "השעות נמחקו אצל כל מי שבקורס", meeting.course_id)


@bp.post("/meeting-requests/<int:request_id>/remove")
@login_required
def remove_request(request_id: int):
    """The lecturer takes a request back, or removes one that was rejected."""
    course_id = _requests().get(request_id).course_id
    EnrollmentService(get_db()).require_manager(course_id, current_user())
    _requests().remove(request_id)
    return _done("הבקשה הוסרה", course_id)


# ---------- what waits for the admins ----------
@bp.get("/admin/hours")
@role_required("admin")
def inbox():
    return render_template("timetable/requests.html", requests=_requests().pending(), days=DAYS, kinds=KINDS)


@bp.post("/admin/hours/<int:request_id>/approve")
@role_required("admin")
def approve(request_id: int):
    """Approve as it is, or with the corrections of the edit window."""
    _requests().approve(request_id, **(_course_hours() if request.form.get("edited") else {}))
    flash("אושר. השינוי מופיע עכשיו אצל כל מי שבקורס", "success")
    return redirect(url_for("timetable.inbox"))


@bp.post("/admin/hours/<int:request_id>/reject")
@role_required("admin")
def reject(request_id: int):
    _requests().reject(request_id, request.form.get("answer", ""))
    flash("הבקשה נדחתה. המרצה יראה את זה בעמוד השעות של הקורס", "success")
    return redirect(url_for("timetable.inbox"))
