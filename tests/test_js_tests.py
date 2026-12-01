"""The browser tests of the sound code (static/js/tests/audio_tests.js) run in a browser, at /debug/js-tests.
Here we check that the page serves them, and that their test vectors match the server's encoding."""
import json
import re
from pathlib import Path

from moodleplus.services.tokens import AudioTokenService

TESTS_JS = Path(__file__).resolve().parent.parent / "moodleplus" / "static" / "js" / "tests" / "audio_tests.js"


def test_js_vectors_match_the_server():
    match = re.search(r"const VECTORS = (\[.*?\]);", TESTS_JS.read_text(encoding="utf-8"))
    vectors = json.loads(match.group(1))
    assert len(vectors) >= 5
    for code, symbols in vectors:
        assert AudioTokenService.symbols(code) == symbols
        assert AudioTokenService.decode(symbols) == code


def test_the_page_loads_the_sound_code_and_its_tests(client):
    html = client.get("/debug/js-tests").get_data(as_text=True)
    for script in ("audio_protocol.js", "audio_emitter.js", "audio_listener.js", "tests/audio_tests.js"):
        assert script in html
