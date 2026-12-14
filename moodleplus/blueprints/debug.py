"""A test page for the sound signal, for checking the room before a lesson."""
from flask import Blueprint, render_template

bp = Blueprint("debug", __name__, url_prefix="/debug")


@bp.get("/audio")
def audio():
    """Plays a test signal on the computer, or listens and shows the decoded code on a phone."""
    return render_template("debug/audio.html")
