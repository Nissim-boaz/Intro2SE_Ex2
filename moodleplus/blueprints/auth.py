"""Sign-in: a Google ID token, or MOCK_AUTH mode for development and demos."""
import ipaddress
from urllib.parse import urlsplit

from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, session, url_for

from ..db import get_db
from ..errors import Forbidden
from ..security import current_user, login_user
from ..errors import ValidationError
from ..services.google_auth import GoogleTokenVerifier
from ..services.signups import SignupService
from ..services.users import UserService

bp = Blueprint("auth", __name__)


def _safe_next(value: str | None) -> str:
    """Where to go after sign-in. Only a path on this site is allowed ("//x" would lead to another site)."""
    if value and value.startswith("/") and not value.startswith("//"):
        return value
    return url_for("courses.index")


def _opened_by_ip() -> bool:
    """True when the page was opened through an IP address rather than a host name."""
    try:
        ipaddress.ip_address(urlsplit("//" + request.host).hostname or "")
    except ValueError:
        return False
    return True


def _sign_in_address() -> str | None:
    """Where to send the sign-in page when it was opened through an IP address.

    Google accepts sign-in only from the origins listed in Google Cloud Console (localhost and
    PUBLIC_URL), never from an IP address such as http://192.168.1.103:5001, so the button there fails
    with origin_mismatch. On an IP address we move to localhost when the browser runs on this same computer
    (that works even when the tunnel is down), and otherwise to PUBLIC_URL. Host names are left alone,
    so a wrong PUBLIC_URL can't cause a redirect loop.
    """
    if not _opened_by_ip():
        return None
    path = request.full_path.rstrip("?")
    address = urlsplit("//" + request.host)
    remote = request.remote_addr or ""
    # this computer first: localhost works here even when the tunnel isn't running
    if remote in ("127.0.0.1", "::1") or remote == address.hostname:
        return f"http://localhost{f':{address.port}' if address.port else ''}{path}"
    public = current_app.config["PUBLIC_URL"]
    return public + path if public else None


@bp.get("/login")
def login():
    """The sign-in page. Remembers where to return to after signing in."""
    if current_user():
        return redirect(_safe_next(request.args.get("next")))
    if current_app.config["GOOGLE_CLIENT_ID"] and (target := _sign_in_address()):
        return redirect(target)
    session["next"] = _safe_next(request.args.get("next"))
    users = UserService(get_db()).list() if current_app.config["MOCK_AUTH"] else []
    return render_template(
        "auth/login.html",
        google_client_id=current_app.config["GOOGLE_CLIENT_ID"],
        google_blocked_here=_opened_by_ip(),
        mock_users=users,
    )


@bp.post("/auth/google")
def google():
    """Check the Google ID token, and sign in the user with that email if they are in the users table."""
    verifier = current_app.extensions.get("google_verifier") or GoogleTokenVerifier(
        current_app.config["GOOGLE_CLIENT_ID"]
    )
    # The browser sends the credential with a fetch from the same site (the Google Identity Services callback),
    # so the session cookie is kept and we can return to the page the user came from.
    payload = request.get_json(silent=True) or request.form
    try:
        info = verifier.verify(payload.get("credential", ""))
    except Forbidden as err:
        return _fail(err.message)
    user = UserService(get_db()).find_by_email(info["email"])
    if user is None:
        return _fail(f"החשבון {info['email']} לא רשום במערכת. אפשר לשלוח בקשת הרשמה, ומנהל המערכת יאשר אותה")
    target = _safe_next(session.get("next"))
    login_user(user, via="google")
    if request.is_json:
        return jsonify(ok=True, next=target)
    return redirect(target)


def _fail(message: str):
    """A failed sign-in: JSON for the fetch, or a message on the sign-in page."""
    if request.is_json:
        return jsonify(ok=False, error=message), 403
    flash(message, "error")
    return redirect(url_for("auth.login"))


@bp.post("/auth/mock")
def mock():
    """Development mode only: sign in as any user picked from the list, with no authentication."""
    if not current_app.config["MOCK_AUTH"]:
        return redirect(url_for("auth.login"))
    user = UserService(get_db()).get(int(request.form["user_id"]))
    target = session.get("next")
    login_user(user, via="mock")
    return redirect(_safe_next(target))


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/signup", methods=["GET", "POST"])
def signup():
    """Open to everyone: someone who isn't in the system asks for access. After an admin approves, they sign in with Google."""
    if current_user():
        return redirect(url_for("courses.index"))
    form = request.form
    if request.method == "POST":
        if form.get("website"):  # the hidden field was filled in: probably a bot. Answer as usual and save nothing
            return render_template("auth/signup.html", sent=form.get("email", ""), form={})
        try:
            req = SignupService(get_db()).submit(form.get("name", ""), form.get("email", ""), form.get("role", ""))
        except ValidationError as err:
            flash(err.message, "error")
            return render_template("auth/signup.html", sent=None, form=form)
        return render_template("auth/signup.html", sent=req.email, form={})
    return render_template("auth/signup.html", sent=None, form={})
