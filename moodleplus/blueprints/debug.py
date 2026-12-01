"""A test page for the sound signal, for checking the room before a lesson."""
from flask import Blueprint, render_template

bp = Blueprint("debug", __name__, url_prefix="/debug")


@bp.get("/audio")
def audio():
    """Plays a test signal on the computer, or listens and shows the decoded code on a phone."""
    return render_template("debug/audio.html")


@bp.get("/js-tests")
def js_tests():
    """Runs the automated tests of the sound code (static/js/tests/audio_tests.js) in this browser."""
    return render_template("debug/js_tests.html")
