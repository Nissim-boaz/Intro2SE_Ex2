"""Requests to the admins. Students and lecturers open them and reply; admins reply and set the status."""
import time

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ..db import get_db
from ..security import current_user, login_required, role_required
from ..services.requests import KEEP_CLOSED_DAYS, STATUSES, RequestService

bp = Blueprint("requests", __name__)


def _service() -> RequestService:
    return RequestService(get_db())


@bp.app_context_processor
def request_badge():
    """The numbers next to "requests" (and "sign-ups" for an admin) in the account menu, on every page."""
    user = current_user()
    if not user:
        return {}
    badges = {"requests_badge": _service().badge_for(user)}
    if user.is_admin:
        from ..services.signups import SignupService

        badges["signups_badge"] = SignupService(get_db()).count()
    return badges


@bp.get("/requests")
@login_required
def index():
    """A user's own requests. An admin goes to the inbox of everyone's requests instead."""
    if current_user().is_admin:
        return redirect(url_for("requests.inbox"))
    return render_template("requests/index.html", items=_service().mine(current_user()), statuses=STATUSES,
                           keep_days=KEEP_CLOSED_DAYS, now=time.time())


@bp.post("/requests")
@login_required
def create():
    req = _service().create(current_user(), request.form.get("subject", ""), request.form.get("body", ""))
    flash("הפנייה נשלחה למנהלי המערכת", "success")
    return redirect(url_for("requests.show", request_id=req.id))


@bp.get("/admin/requests")
@role_required("admin")
def inbox():
    """The admins' inbox, with a count for each status. "open" = new + in progress."""
    status = request.args.get("status") or "open"
    service = _service()
    everything = service.all()
    counts = {key: sum(1 for r in everything if r.status == key) for key in STATUSES}
    counts["open"] = counts["new"] + counts["in_progress"]
    # All requests are sent, and the browser filters them by status without reloading the page
    return render_template("requests/inbox.html", items=everything, status=status, counts=counts,
                           statuses=STATUSES, keep_days=KEEP_CLOSED_DAYS, now=time.time())


@bp.get("/requests/<int:request_id>")
@login_required
def show(request_id: int):
    """One request and its replies. When its author opens it, the new replies are marked as seen."""
    service = _service()
    req = service.get_visible(request_id, current_user())
    if req.user_id == current_user().id:
        service.mark_seen(request_id, current_user())
    if current_user().is_admin:
        back_url, back_label = url_for("requests.inbox"), "פניות"
    else:
        back_url, back_label = url_for("requests.index"), "הפניות שלי"
    return render_template("requests/show.html", req=req, thread=service.thread(request_id, current_user()),
                           statuses=STATUSES, keep_days=KEEP_CLOSED_DAYS, now=time.time(),
                           back_url=back_url, back_label=back_label)


@bp.post("/requests/<int:request_id>/reply")
@login_required
def reply(request_id: int):
    """Add a reply. An admin can reply as "the team" instead of by name."""
    _service().reply(request_id, current_user(), request.form.get("body", ""),
                     as_team=request.form.get("as_team") == "1")
    return redirect(url_for("requests.show", request_id=request_id) + "#reply")


@bp.post("/requests/<int:request_id>/status")
@role_required("admin")
def set_status(request_id: int):
    req = _service().set_status(request_id, current_user(), request.form.get("status", ""))
    flash(f"הסטטוס עודכן: {req.status_label}", "success")
    return redirect(url_for("requests.show", request_id=request_id))
