"""Public pages: privacy policy and terms of use. Open to everyone, signed in or not (Google requires them)."""
from flask import Blueprint, current_app, render_template

bp = Blueprint("pages", __name__)


def _contact() -> str:
    """The contact address shown on the pages: the main admin's email."""
    return current_app.config["ADMIN_EMAIL"]


@bp.get("/privacy")
def privacy():
    return render_template("pages/privacy.html", contact_email=_contact())


@bp.get("/terms")
def terms():
    return render_template("pages/terms.html", contact_email=_contact())
