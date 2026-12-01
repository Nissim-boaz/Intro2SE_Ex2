"""Moodle+: a course website with attendance, chat, polls and recordings."""
from datetime import timedelta

from dotenv import load_dotenv
from flask import Flask, flash, jsonify, redirect, render_template, request
from flask.sessions import SecureCookieSessionInterface
from werkzeug.middleware.proxy_fix import ProxyFix

from . import db
from .errors import ServiceError
from .security import current_user, load_current_user


class ConfigError(RuntimeError):
    """A missing setting the server can't run without. The message says what to fix."""


class _SessionInterface(SecureCookieSessionInterface):
    """Marks the session cookie Secure when the request came over HTTPS (through the Funnel).
    On plain http://localhost the cookie stays normal, so local sign-in still works."""

    def get_cookie_secure(self, app) -> bool:
        return bool(app.config.get("SESSION_COOKIE_SECURE")) or request.is_secure


# Secrets that are public (in the code or in .env.example). Anyone who knows the secret can forge a session
# for any user, admin included, and compute the attendance code without hearing the sound
KNOWN_SECRETS = {"dev-secret-change-me", "change-me-to-a-long-random-string"}
MIN_SECRET_LENGTH = 32


def check_config(config) -> None:
    """Refuse to start when nobody could sign in (no mock mode and no Google client ID),
    or when real sign-in is on with a secret that is missing, public or short."""
    if not config.get("MOCK_AUTH") and not config.get("GOOGLE_CLIENT_ID"):
        raise ConfigError(
            "MOCK_AUTH=0 but GOOGLE_CLIENT_ID is not set, so nobody could sign in.\n"
            "Put the OAuth Client ID from Google Cloud Console in .env (GOOGLE_CLIENT_ID=...),\n"
            "or set MOCK_AUTH=1 for development."
        )
    secret = config.get("SECRET_KEY") or ""
    if not config.get("MOCK_AUTH") and not config.get("TESTING") and (
        secret in KNOWN_SECRETS or len(secret) < MIN_SECRET_LENGTH
    ):
        raise ConfigError(
            f"SECRET_KEY is missing, public or shorter than {MIN_SECRET_LENGTH} characters.\n"
            "With a known secret anyone can sign in as the admin and check in without the sound.\n"
            "Create one with: python -c \"import secrets; print(secrets.token_hex(32))\"\n"
            "and put it in .env (SECRET_KEY=...)."
        )


def create_app(config_object=None, **overrides) -> Flask:
    """Build the Flask app: load settings, set up the DB, routes, error pages and background jobs."""
    load_dotenv()
    from .config import Config

    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(config_object or Config)
    app.config.update(overrides)
    check_config(app.config)
    app.session_interface = _SessionInterface()
    app.permanent_session_lifetime = timedelta(days=30)
    if app.config.get("TRUST_PROXY"):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    db.init_app(app)
    from . import web_speed

    web_speed.init_app(app)
    _ensure_admin(app)
    _register_blueprints(app)
    _register_filters(app)
    _register_handlers(app)
    _start_jobs(app)
    return app


def _ensure_admin(app: Flask) -> None:
    """Make sure the main admin (ADMIN_EMAIL) exists before the first request."""
    from .services.users import UserService

    conn = db.connect(app.config["DATABASE"])
    try:
        UserService(conn).ensure_admin(app.config["ADMIN_EMAIL"])
    finally:
        conn.close()


def _register_blueprints(app: Flask) -> None:
    """Register the route modules. Optional modules that are missing are skipped."""
    from .blueprints import admin, auth, courses

    for module in (auth, admin, courses):
        app.register_blueprint(module.bp)

    for name in ("pages", "content", "assignments", "grades", "requests", "attendance", "chat", "polls", "recordings", "debug"):
        try:
            module = __import__(f"moodleplus.blueprints.{name}", fromlist=["bp"])
        except ModuleNotFoundError:
            continue
        app.register_blueprint(module.bp)
        if hasattr(module, "page_bp"):  # HTML pages of a module whose main bp is an API
            app.register_blueprint(module.page_bp)


def _start_jobs(app: Flask) -> None:
    """Start the background threads for recordings and AI grading (not in tests)."""
    if not app.config.get("START_JOB_RUNNER"):
        return
    try:
        from .services.recordings import start_runner
    except ImportError:
        return
    start_runner(app)
    from .services.ai_grading import start_grading_runner

    start_grading_runner(app)


HEBREW_MONTHS = ("ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי", "אוגוסט",
                 "ספטמבר", "אוקטובר", "נובמבר", "דצמבר")


def date_he(value: str) -> str:
    """'2026-11-20 07:28:49' (UTC, from SQLite) -> '20 בנובמבר 2026' in local time."""
    from datetime import datetime, timezone

    try:
        dt = datetime.fromisoformat(str(value)).replace(tzinfo=timezone.utc).astimezone()
    except ValueError:
        return str(value)[:10]
    return f"{dt.day} ב{HEBREW_MONTHS[dt.month - 1]} {dt.year}"


def _wants_json() -> bool:
    """True for API calls, which get errors as JSON instead of an HTML page."""
    return request.path.startswith("/api/") or request.is_json


def _register_filters(app: Flask) -> None:
    """Template filters for dates, times and grades, and the current user in every template."""
    from .services.assignments import left_he, when_he
    from .services.gradebook import fmt_grade, tone
    from .services.llm import fmt_time
    from .models import greeting_name, name_initial

    app.jinja_env.filters["clock"] = fmt_time
    app.jinja_env.filters["date_he"] = date_he
    app.jinja_env.filters["when_he"] = when_he
    app.jinja_env.filters["left_he"] = left_he
    app.jinja_env.filters["grade"] = fmt_grade
    app.jinja_env.filters["tone"] = tone
    app.jinja_env.filters["initial"] = name_initial
    app.jinja_env.filters["greeting_name"] = greeting_name

    @app.context_processor
    def inject_user():
        return {"user": current_user(), "mock_auth": app.config["MOCK_AUTH"]}


def _register_handlers(app: Flask) -> None:
    """Load the signed-in user on every request, and turn errors into a message or an error page."""
    app.before_request(load_current_user)

    @app.errorhandler(ServiceError)
    def handle_service_error(err: ServiceError):
        # A form gets the message as a flash on the page it came from; an API call gets JSON
        if _wants_json():
            return jsonify(ok=False, error=err.message), err.status
        flash(err.message, "error")
        return redirect(request.referrer or "/")

    @app.errorhandler(403)
    def forbidden(_e):
        if _wants_json():
            return jsonify(ok=False, error="אין לך הרשאה לפעולה הזו"), 403
        return render_template("error.html", title="אין גישה",
                               message="אין לך הרשאה לעמוד הזה."), 403

    @app.errorhandler(404)
    def not_found(_e):
        if _wants_json():
            return jsonify(ok=False, error="לא נמצא"), 404
        return render_template("error.html", title="העמוד לא נמצא",
                               message="אולי הקישור ישן, או שהעמוד נמחק."), 404

    @app.errorhandler(401)
    def unauthorized(_e):
        return jsonify(ok=False, error="צריך להתחבר מחדש"), 401
