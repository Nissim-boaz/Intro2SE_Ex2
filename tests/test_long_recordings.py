"""Long recordings: upload in pieces, transcription in parts, and what happens when something stops in the middle."""
import io
import wave
from types import SimpleNamespace

import numpy as np
import pytest

from moodleplus.db import connect
from moodleplus.errors import NotFound, ValidationError
from moodleplus.services import recording_uploads
from moodleplus.services.content import FileStore
from moodleplus.services.courses import CourseService, EnrollmentService
from moodleplus.services.llm import LessonSummarizer
from moodleplus.services.long_transcription import AudioSplitter, Chunk
from moodleplus.services.recording_uploads import KEEP_SECONDS, OutOfPlace, RecordingUploads
from moodleplus.services.recordings import RecordingService
from moodleplus.services.transcription import (BadTranscript, FallbackTranscriber, GeminiTranscriber, Segment, Transcriber,
                                               WhisperTranscriber, Word, build_transcriber, check_words, group_words)
from moodleplus.services.users import UserService
from tests.conftest import login
from tests.test_recordings import FakeLLM, _upload

RATE = 16000


def _wav(path, seconds, quiet=()):
    """A noisy wav with silence at the given (start, end) times."""
    rng = np.random.default_rng(1)
    samples = rng.integers(-8000, 8000, int(seconds * RATE), dtype=np.int16)
    for start, end in quiet:
        samples[int(start * RATE):int(end * RATE)] = 0
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", ""))
        w.writeframes(samples.tobytes())
    return str(path)


class FakeExtractor:
    """Instead of ffmpeg: a ready wav, whatever the uploaded file is."""

    def __init__(self, wav):
        self.wav = wav

    def extract(self, media_path, out_dir):
        return self.wav


class PartTranscriber(Transcriber):
    """Returns one line per part, and fails on the parts (by length) that `fail` says."""

    def __init__(self, fail=lambda n: False):
        self.fail = fail
        self.calls = 0

    def transcribe(self, media_path, hint=None):
        self.calls += 1
        with wave.open(media_path) as w:
            seconds = w.getnframes() / RATE
        if self.fail(self.calls):
            raise RuntimeError("נפל באמצע")
        return [Segment(1.0, 2.0, f"חלק של {seconds:.0f} שניות")]


# ---------- splitting ----------
def test_cuts_are_at_the_quiet_moment_near_the_target(tmp_path):
    wav = _wav(tmp_path / "a.wav", 22, quiet=[(5, 6), (11, 12)])
    chunks = AudioSplitter(chunk_seconds=10, search_seconds=2).plan(wav)
    assert [c.index for c in chunks] == [0, 1]
    assert 11 <= chunks[0].end <= 12 and chunks[1].start == chunks[0].end
    assert chunks[0].start == 0 and chunks[-1].end == 22


def test_parts_cover_everything_with_no_gap_and_plan_is_repeatable(tmp_path):
    wav = _wav(tmp_path / "a.wav", 47)
    splitter = AudioSplitter(chunk_seconds=10, search_seconds=2)
    chunks = splitter.plan(wav)
    assert all(a.end == b.start for a, b in zip(chunks, chunks[1:])) and chunks[-1].end == 47
    assert max(c.end - c.start for c in chunks) <= 14
    assert splitter.plan(wav) == chunks
    total = 0
    for c in chunks:
        with wave.open(splitter.cut(wav, c, str(tmp_path))) as w:
            total += w.getnframes()
    assert total == 47 * RATE  # not one sample lost or repeated


def test_short_recording_stays_in_one_part(tmp_path):
    assert AudioSplitter().plan(_wav(tmp_path / "a.wav", 3)) == [Chunk(0, 0.0, 3.0)]


# ---------- transcription in parts ----------
@pytest.fixture
def long_rec(db, people, tmp_path):
    service = RecordingService(db, FileStore(str(tmp_path / "files")))
    splitter = AudioSplitter(chunk_seconds=10, search_seconds=2,
                             extractor=FakeExtractor(_wav(tmp_path / "long.wav", 45)))
    return SimpleNamespace(service=service, splitter=splitter, id=_upload(service, people["course"].id).id, db=db)


def _parts(db):
    return db.execute("SELECT COUNT(*) FROM recording_parts").fetchone()[0]


def test_times_are_in_the_whole_recording_and_in_order(long_rec):
    done = long_rec.service.process(long_rec.id, PartTranscriber(), LessonSummarizer(FakeLLM()), long_rec.splitter)
    assert done.status == "ready"
    starts = [s["start"] for s in done.transcript]
    assert len(starts) >= 4 and starts == sorted(starts)
    assert starts[0] == 1.0 and starts[-1] > 30
    assert _parts(long_rec.db) == 0  # the parts are no longer needed


def test_retry_continues_from_the_finished_parts(long_rec):
    broken = PartTranscriber(fail=lambda n: n == 3)
    failed = long_rec.service.process(long_rec.id, broken, LessonSummarizer(FakeLLM()), long_rec.splitter)
    assert failed.status == "failed" and not failed.transcript
    assert _parts(long_rec.db) == 2

    total = len(long_rec.splitter.plan(long_rec.splitter.extractor.wav))
    long_rec.service.retry(long_rec.id)
    fixed = PartTranscriber()
    done = long_rec.service.process(long_rec.id, fixed, LessonSummarizer(FakeLLM()), long_rec.splitter)
    assert done.status == "ready" and len(done.transcript) == total
    assert fixed.calls == total - 2


def test_saved_part_of_another_plan_is_not_used(long_rec):
    long_rec.db.execute("INSERT INTO recording_parts VALUES (?, 1, 3.5, '[]')", (long_rec.id,))
    t = PartTranscriber()
    done = long_rec.service.process(long_rec.id, t, LessonSummarizer(FakeLLM()), long_rec.splitter)
    assert t.calls == len(done.transcript) == len(long_rec.splitter.plan(long_rec.splitter.extractor.wav))


def test_progress_in_percent(long_rec):
    seen = []

    class Watching(PartTranscriber):
        def transcribe(self, media_path, hint=None):
            seen.append(long_rec.service.progress(long_rec.id))
            return super().transcribe(media_path, hint)

    assert long_rec.service.progress(long_rec.id) is None  # hasn't started
    # its own connection isn't needed here: with parallel=1 the parts run while the main thread only waits
    long_rec.service.process(long_rec.id, Watching(), LessonSummarizer(FakeLLM()), long_rec.splitter)
    assert seen[0] == 0 and all(0 <= p <= 100 for p in seen)
    assert long_rec.service.progress(long_rec.id) is None  # finished


def test_deleting_the_recording_stops_the_transcription(long_rec):
    class DeletesMeanwhile(PartTranscriber):
        def transcribe(self, media_path, hint=None):
            if self.calls == 0:
                long_rec.service.delete(long_rec.id)
            return super().transcribe(media_path, hint)

    t = DeletesMeanwhile()
    with pytest.raises(NotFound):  # the runner ignores it
        long_rec.service.process(long_rec.id, t, LessonSummarizer(FakeLLM()), long_rec.splitter)
    assert t.calls <= 2 and _parts(long_rec.db) == 0


def test_list_does_not_read_transcripts(long_rec, people):
    long_rec.service.process(long_rec.id, PartTranscriber(), LessonSummarizer(FakeLLM()), long_rec.splitter)
    [card] = long_rec.service.list(people["course"].id)
    assert card.transcript == [] and card.chapters and card.status == "ready"
    assert long_rec.service.get(long_rec.id).transcript


# ---------- Gemini transcription ----------
def test_words_become_lines_by_sentence_pause_and_length():
    words = [Word(0, 1, "שלום"), Word(1, 5, "לכולם."), Word(5, 6, "היום"), Word(9, 10, "אחרי"), Word(10, 11, "הפסקה")]
    assert group_words(words) == [Segment(0, 5, "שלום לכולם."), Segment(5, 6, "היום"), Segment(9, 11, "אחרי הפסקה")]
    steady = [Word(i, i + 1, "מילה") for i in range(40)]
    assert all(s.end - s.start <= 15 for s in group_words(steady))
    assert group_words([]) == []


def test_impossible_answers_are_refused():
    ok = [Word(i, i + 0.5, "מילה") for i in range(100)]
    check_words(ok, "טקסט")
    check_words([], "")  # silence
    with pytest.raises(BadTranscript):
        check_words(ok + ok, "טקסט")  # the text repeated, with times from the beginning
    with pytest.raises(BadTranscript):
        check_words([], "טקסט בלי זמנים")
    with pytest.raises(BadTranscript):
        check_words([Word(i / 100, i / 100, "מילה") for i in range(300)], "טקסט")


class _ApiError(Exception):
    def __init__(self, code):
        super().__init__(str(code))
        self.status_code = code


def _gemini(script):
    """A GeminiTranscriber with scripted answers instead of the network. It records how long it waited."""
    class Scripted(GeminiTranscriber):
        def _request(self, audio, terms):
            self.requests += 1
            result = script.pop(0)
            if isinstance(result, Exception):
                raise result
            return result, " ".join(w.text for w in result)

    waits, now = [], [0.0]
    t = Scripted("key", extractor=SimpleNamespace(compress=lambda path, out: path), sleep=waits.append, clock=lambda: now[0])
    t.requests, t.waits, t.now = 0, waits, now
    return t


WORDS = [Word(0, 1, "שלום")]


def test_gemini_waits_and_tries_again_when_busy():
    t = _gemini([_ApiError(503), _ApiError(429), WORDS])
    assert t.transcribe("a.wav") == [Segment(0, 1, "שלום")]
    assert t.waits == [2, 30]  # the per-minute limit needs a longer wait


def test_gemini_tries_again_after_an_impossible_answer():
    t = _gemini([[Word(50, 51, "א"), Word(0, 1, "ב")], WORDS])
    assert t.transcribe("a.wav") and t.requests == 2


def test_gemini_does_not_repeat_a_hopeless_request():
    t = _gemini([_ApiError(403), WORDS])
    with pytest.raises(_ApiError):
        t.transcribe("a.wav")
    assert t.requests == 1 and t.waits == []


def test_gemini_down_is_remembered_so_the_next_parts_move_on_quickly():
    rounds = len(GeminiTranscriber.DELAYS) + 1
    t = _gemini([_ApiError(503)] * (rounds + 1) + [WORDS])
    with pytest.raises(_ApiError):
        t.transcribe("a.wav")
    assert t.requests == rounds
    with pytest.raises(_ApiError):
        t.transcribe("b.wav")
    assert t.requests == rounds + 1  # one try only
    t.now[0] += GeminiTranscriber.DOWN_SECONDS + 1
    assert t.transcribe("c.wav")


def test_words_are_read_from_the_answer():
    note = lambda **k: SimpleNamespace(type="word_info", **k)
    answer = SimpleNamespace(steps=[
        SimpleNamespace(type="user_input", content=[SimpleNamespace(type="audio")]),
        SimpleNamespace(type="model_output", content=[SimpleNamespace(annotations=[
            note(text="שלום", start_offset="0.880s", end_offset="1.120s"),
            note(text="", start_offset="1.2s", end_offset="1.3s"),
            note(text="בלי זמן", start_offset=None, end_offset=None)])]),
    ])
    assert GeminiTranscriber._words(answer) == [Word(0.88, 1.12, "שלום")]


def test_backup_is_used_when_the_main_transcription_fails():
    class Broken(Transcriber):
        parallel = 4

        def transcribe(self, media_path, hint=None):
            raise RuntimeError("אין רשת")

    class Backup(Transcriber):
        def transcribe(self, media_path, hint=None):
            return [Segment(0, 1, hint)]

    t = FallbackTranscriber(Broken(), Backup())
    assert t.parallel == 4 and t.transcribe("a.wav", hint="רמז") == [Segment(0, 1, "רמז")]


def test_settings_choose_the_transcriber():
    cfg = {"TRANSCRIBER": "gemini", "GEMINI_API_KEY": "k", "GEMINI_TRANSCRIBE_MODEL": "m", "WHISPER_MODEL": "small"}
    assert isinstance(build_transcriber(cfg), FallbackTranscriber)
    assert isinstance(build_transcriber({**cfg, "GEMINI_API_KEY": ""}), WhisperTranscriber)
    assert isinstance(build_transcriber({**cfg, "TRANSCRIBER": "whisper"}), WhisperTranscriber)


# ---------- upload in pieces ----------
@pytest.fixture
def ups(db, people, tmp_path):
    files = FileStore(str(tmp_path / "files"))
    now = [1000.0]
    return SimpleNamespace(
        uploads=RecordingUploads(db, files, max_bytes=1000, clock=lambda: now[0]), now=now, files=files,
        recordings=RecordingService(db, files), course=people["course"].id, me=people["lecturer"].id, other=people["s1"].id)


def _start(u, size=10, modified="1", filename="זום.mp4"):
    return u.uploads.start(u.course, u.me, "שיעור 5", filename, "video/mp4", size, modified)


def _put(u, token, at, data):
    return u.uploads.write(token, u.me, at, len(data), io.BytesIO(data))


def test_pieces_become_a_draft_recording(ups):
    up = _start(ups)
    assert _put(ups, up.token, 0, b"01234") == 5
    assert _put(ups, up.token, 5, b"56789") == 10
    rec, new = ups.uploads.finish(up.token, ups.me, ups.recordings)
    assert new and rec.title == "שיעור 5" and not rec.published and rec.uploaded_by == ups.me
    assert ups.files.path(rec.file_path).read_bytes() == b"0123456789"
    again, new = ups.uploads.finish(up.token, ups.me, ups.recordings)  # the first answer got lost
    assert again.id == rec.id and not new
    assert _start(ups).token != up.token  # the same file again is a new upload


def test_choosing_the_same_file_again_continues(ups):
    up = _start(ups)
    _put(ups, up.token, 0, b"0123")
    again = _start(ups)
    assert again.token == up.token and again.received == 4
    assert _start(ups, modified="2").token != up.token  # the file changed


def test_connection_drops_in_the_middle_of_a_piece(ups):
    class Dropped:
        def __init__(self):
            self.data = [b"012", b""]

        def read(self, n):
            return self.data.pop(0)

    up = _start(ups)
    assert ups.uploads.write(up.token, ups.me, 0, 5, Dropped()) == 3
    with pytest.raises(OutOfPlace):
        _put(ups, up.token, 5, b"56789")  # a hole is refused
    with pytest.raises(OutOfPlace):
        ups.uploads.finish(up.token, ups.me, ups.recordings)
    _put(ups, up.token, 0, b"01234")  # the same piece again
    _put(ups, up.token, 5, b"56789")
    rec, _ = ups.uploads.finish(up.token, ups.me, ups.recordings)
    assert ups.files.path(rec.file_path).read_bytes() == b"0123456789"


def test_bad_uploads_are_refused(ups, monkeypatch):
    for bad in (dict(size=1001), dict(size=0), dict(size="10"), dict(filename="notes.pdf"), dict(filename="")):
        with pytest.raises(ValidationError):
            _start(ups, **bad)
    up = _start(ups)
    with pytest.raises(ValidationError):
        _put(ups, up.token, 0, b"x" * 11)  # more than the file's size
    monkeypatch.setattr(recording_uploads.shutil, "disk_usage", lambda p: SimpleNamespace(free=5))
    with pytest.raises(ValidationError) as err:
        _start(ups, modified="new")
    assert "מקום" in str(err.value)


def test_uploads_are_private_and_can_be_cancelled(ups):
    up = _start(ups)
    _put(ups, up.token, 0, b"0123")
    for action in (lambda: ups.uploads.get(up.token, ups.other), lambda: ups.uploads.cancel(up.token, ups.other)):
        with pytest.raises(NotFound):
            action()
    ups.uploads.cancel(up.token, ups.me)
    assert list(ups.files.path("recording_uploads").iterdir()) == []


def test_abandoned_uploads_are_deleted(ups):
    old = _start(ups)
    ups.now[0] += KEEP_SECONDS + 1
    new = _start(ups, modified="2")
    with pytest.raises(NotFound):
        ups.uploads.get(old.token, ups.me)
    assert [p.stem for p in ups.files.path("recording_uploads").iterdir()] == [new.token]


def test_upload_over_http(app, client):
    conn = connect(app.config["DATABASE"])
    users = UserService(conn)
    lect = users.create("l@test.ac.il", "מרצה", "lecturer")
    stud = users.create("s@test.ac.il", "סטודנט", "student")
    course = CourseService(conn).create("קורס")
    EnrollmentService(conn).enroll_many(course.id, [lect, stud])
    conn.close()
    info = {"filename": "zoom.mp4", "size": 6, "mime": "video/mp4", "title": "שיעור", "modified": "1"}
    url = f"/api/courses/{course.id}/recording-uploads"

    login(client, stud.id)
    assert client.post(url, json=info).status_code == 403
    login(client, lect.id)
    up = client.post(url, json=info).get_json()
    piece = f"/api/recording-uploads/{up['token']}"
    assert up["received"] == 0 and client.put(f"{piece}?at=0", data=b"abc").get_json()["received"] == 3
    res = client.put(f"{piece}?at=5", data=b"f")
    assert res.status_code == 409 and res.get_json()["ok"] is False
    login(client, stud.id)
    assert client.get(piece).status_code == 404
    login(client, lect.id)
    assert client.get(piece).get_json()["received"] == 3
    assert client.post(f"{piece}/finish").status_code == 409  # not everything arrived
    client.put(f"{piece}?at=3", data=b"def")
    page = client.post(f"{piece}/finish").get_json()["url"]
    res = client.get("/recordings/1/media")
    assert page == "/recordings/1" and res.data == b"abcdef"
    res.close()
    assert client.get("/api/recordings/1/status").get_json()["progress"] is None
