"""The signed-in user, and permission checks by role."""
from functools import wraps

from flask import abort, current_app, g, redirect, request, session, url_for

from .db import get_db
from .errors import NotFound
from .models import User
from .services.users import UserService


def load_current_user() -> None:
    """Runs before every request: puts the signed-in user (or None) in g.user."""
    g.user = None
    user_id = session.get("user_id")
    # Someone who signed in with no authentication (MOCK_AUTH) is signed out once mock mode is off.
    # Otherwise they would skip Google
    if user_id and session.get("via") != "google" and not current_app.config.get("MOCK_AUTH"):
        session.clear()
        return
    if user_id:
        try:
            g.user = UserService(get_db()).get(user_id)
        except NotFound:  # the user was deleted
            session.clear()


def current_user() -> User | None:
    """The signed-in user, or None."""
    return g.get("user")


def login_user(user: User, via: str) -> None:
    """Start a session. via: "google" (a checked ID token) or "mock" (development mode, no authentication)."""
    session.clear()
    session["user_id"] = user.id
    session["via"] = via
    session.permanent = True


def login_required(view):
    """Decorator: a page sends a signed-out visitor to sign in and then back; an API call gets 401."""

    @wraps(view)
    def wrapper(*args, **kwargs):
        if current_user() is None:
            if request.path.startswith("/api/"):
                abort(401)
            return redirect(url_for("auth.login", next=request.full_path))
        return view(*args, **kwargs)

    return wrapper


def role_required(*roles: str):
    """Decorator: only users with one of these site roles get in (others get 403)."""

    def decorator(view):
        @wraps(view)
        @login_required
        def wrapper(*args, **kwargs):
            if current_user().role not in roles:
                abort(403)
            return view(*args, **kwargs)

        return wrapper

    return decorator
