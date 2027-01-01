"""What the AI writes about a lesson: waiting for a good model, the prompts and the cleanup of the answers,
the list of terms for the transcription, and showing formulas inside Hebrew text."""
import io
import re
import threading
import time
from html import unescape

import pytest
from werkzeug.datastructures import FileStorage

from moodleplus.db import connect
from moodleplus.errors import ValidationError
from moodleplus.services.content import FileStore
from moodleplus.services.courses import CourseService, EnrollmentService
from moodleplus.services.llm import (
    CourseTermsWriter, GeminiProvider, LessonFeedbackWriter, LessonSummarizer, LLMError, chapter_range, locate_quote, to_seconds,
)
from moodleplus.services.recordings import BackgroundJobRunner, RecordingService
from moodleplus.services.transcription import DEFAULT_TERMS, GeminiTranscriber, LessonHint, Segment
from moodleplus.services.users import UserService
from moodleplus.text import isolate_formulas
from tests.conftest import login
from tests.test_recordings import FakeLLM, FakeTranscriber, _ApiError

LESSON = [Segment(0, 20, "היום נדבר על גרפים"), Segment(3725, 3740, "עכשיו ההוכחה"), Segment(5200, 5209, "זהו")]


# ---------- waiting for a good model ----------
LESSON_PROMPT = "x" * 60_000  # as long as the prompt of an hour and a half of speech


class FakeTime:
    """A clock that moves only when someone sleeps on it."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class _NoAnswer(Exception):
    """A model that kept us waiting this many seconds and said nothing."""

    def __init__(self, seconds):
        super().__init__("The read operation timed out")
        self.seconds = seconds


def _patient(script, patience=300, fallbacks=("second", "weak"), **options):
    """A provider with two good models and a weak one, and scripted answers: {model: [answer or error, ...]}."""

    class Scripted(GeminiProvider):
        def _call(self, model, prompt, files=None):
            self.calls.append(model)
            result = script[model].pop(0)
            if isinstance(result, _NoAnswer):
                time.sleep(result.seconds)
            if isinstance(result, Exception):
                raise result
            return result

    time = FakeTime()
    p = Scripted("key", "main", fallbacks=list(fallbacks), patience_seconds=patience, busy_until={},
                 clock=time, sleep=time.sleep, **options)
    p.calls = []
    p.time = time
    return p


def test_a_background_job_waits_for_a_good_model():
    p = _patient({"main": [_ApiError(503), _ApiError(503), '{"by": "main"}'], "second": [_ApiError(503)] * 2, "weak": []})
    assert p.generate_json(LESSON_PROMPT) == {"by": "main"}
    assert p.calls == ["main", "second"] * 2 + ["main"]  # the weak model wasn't asked at all
    assert 1000 < p.time.now < 1300


def test_the_weak_model_answers_when_patience_runs_out():
    p = _patient({"main": [_ApiError(503)] * 99, "second": [_ApiError(503)] * 99, "weak": ['{"by": "weak"}']}, patience=60)
    assert p.generate_json(LESSON_PROMPT) == {"by": "weak"}
    assert p.calls[-1] == "weak" and p.calls.count("weak") == 1
    assert p.time.now >= 1060


def test_a_model_that_does_not_answer_does_not_take_the_turn_of_the_others():
    p = _patient({"main": [_NoAnswer(300)], "second": ['{"by": "second"}'], "weak": []}, patience=120)
    assert p.generate_json(LESSON_PROMPT) == {"by": "second"} and p.calls == ["main", "second"]
    p = _patient({"main": [_NoAnswer(300)] * 9, "second": [_NoAnswer(300)] * 9, "weak": ['{"by": "weak"}']}, patience=120)
    assert p.generate_json(LESSON_PROMPT) == {"by": "weak"} and p.calls == ["main", "second", "weak"]


def test_no_waiting_for_a_model_that_does_not_exist():
    p = _patient({"main": [_ApiError(404)], "second": [_ApiError(404)], "weak": ['{"by": "weak"}']})
    assert p.generate_json(LESSON_PROMPT) == {"by": "weak"}
    assert p.calls == ["main", "second", "weak"] and p.time.now == 1000


class _QuotaError(_ApiError):
    """A used-up quota, as Google reports it: with the time until it is renewed."""

    def __init__(self, seconds):
        super().__init__(429)
        self.details = {"error": {"details": [{"@type": "QuotaFailure"}, {"@type": "RetryInfo", "retryDelay": f"{seconds}s"}]}}


def test_a_model_whose_daily_quota_is_used_up_is_left_until_tomorrow():
    busy = {}
    p = _patient({"main": [_QuotaError(67783)], "second": [_ApiError(503), '{"by": "second"}'], "weak": []})
    p.busy_until = busy
    assert p.generate_json(LESSON_PROMPT) == {"by": "second"}
    assert p.calls == ["main", "second", "second"]  # no second request to a model that can't answer today
    later = _patient({"main": [], "second": ['{"by": "second"}'], "weak": []})
    later.busy_until = busy
    later.time.now = p.time.now + 3600
    assert later.generate_json(LESSON_PROMPT) == {"by": "second"} and later.calls == ["second"]


@pytest.mark.parametrize("errors, message", [
    ([_ApiError(503), _QuotaError(50_000), _NoAnswer(5)], "Gemini לא ענה כרגע. נסה שוב בעוד כמה דקות"),
    ([_QuotaError(50_000), _QuotaError(58_000), _QuotaError(51_000)], "המכסה היומית של Gemini נגמרה. אפשר לנסות שוב בעוד 14 שעות"),
    ([_ApiError(400)] * 3, "Gemini לא ענה כרגע. נסה שוב בעוד כמה דקות (שגיאה 400)"),
])
def test_a_failure_is_told_in_plain_words(errors, message):
    p = _patient({model: [err] * 9 for model, err in zip(("main", "second", "weak"), errors)}, patience=30)
    with pytest.raises(LLMError) as failure:
        p.generate_json(LESSON_PROMPT)
    assert str(failure.value) == message  # the details are in the log


def test_a_per_minute_limit_is_only_a_short_wait():
    p = _patient({"main": [_QuotaError(20), '{"by": "main"}'], "second": [_ApiError(503)], "weak": []})
    assert p.generate_json(LESSON_PROMPT) == {"by": "main"}


def test_waiting_does_not_burn_the_daily_quota():
    p = _patient({"main": [_ApiError(503)] * 99, "second": [_ApiError(503)] * 99, "weak": ['{"by": "weak"}']}, patience=480)
    p.generate_json(LESSON_PROMPT)
    assert p.calls.count("main") <= 6  # of the 20 requests a day that a free model gets


def test_a_short_clip_does_not_wait_long():
    p = _patient({"main": [_ApiError(503)] * 99, "second": [_ApiError(503)] * 99, "weak": ['{"by": "weak"}'] * 2}, patience=480)
    assert p.generate_json("x" * 3000) == {"by": "weak"}
    assert p.time.now <= 1060 and "second" in p.calls  # every good model got a chance, and the wait was short
    p.calls.clear()
    p.generate_json("x" * 3000)
    assert p.calls[:2] == ["main", "second"]  # overloaded a minute ago, but maybe free by now


def test_the_provider_says_when_the_weak_model_answered():
    good = _patient({"main": ['{"summary": "ס"}'], "second": [], "weak": []})
    assert not LessonSummarizer(good).summarize(LESSON).weak
    bad = _patient({"main": [_ApiError(404)], "second": [_ApiError(404)], "weak": ['{"summary": "ס"}', '{"overall": "מ"}']})
    assert LessonSummarizer(bad).summarize(LESSON).weak and LessonFeedbackWriter(bad).write(LESSON).weak


def test_a_single_model_is_a_choice_and_not_a_compromise():
    p = _patient({"main": [_ApiError(503), '{"summary": "ס"}']}, fallbacks=[])
    assert not LessonSummarizer(p).summarize(LESSON).weak and p.calls == ["main", "main"]


def test_small_requests_start_with_the_fast_model():
    p = _patient({"main": ['{"by": "main"}'], "second": [_ApiError(503)], "weak": [_ApiError(503)]}, patience=0, prefer_fast=True)
    assert p.generate_json(LESSON_PROMPT) == {"by": "main"}
    assert p.calls == ["weak", "second", "main"] and not p.weak


def test_a_dropped_connection_is_tried_again():
    class TransportError(Exception):  # the base of the network errors in the HTTP library that google-genai uses
        pass

    class ReadError(TransportError):
        pass

    p = _patient({"main": [ReadError("connection closed"), '{"by": "main"}']}, patience=0, fallbacks=[])
    assert p.generate_json(LESSON_PROMPT) == {"by": "main"}


# ---------- times ----------
def test_times_the_model_writes():
    assert to_seconds("12:30") == 750 and to_seconds("1:02:05") == 3725 and to_seconds("[5:00]") == 300
    assert to_seconds(300) == 300 and to_seconds("300") == 300 and to_seconds("7.6") == 7.6
    for bad in ("x", None, "", "nan", "inf", "-5"):
        assert to_seconds(bad) is None


def test_the_transcript_shows_the_same_times_as_the_page():
    llm = FakeLLM()
    LessonSummarizer(llm).summarize(LESSON)
    assert "[0:00] היום נדבר על גרפים" in llm.prompts[0] and "[1:02:05] עכשיו ההוכחה" in llm.prompts[0]


def test_chapters_and_feedback_accept_clock_times():
    chapters = [{"start": "1:02:05", "title": "ההוכחה"}, {"start": "0:00", "title": "פתיחה"}, {"start": "9:99:99", "title": "אחרי הסוף"}]
    assert LessonSummarizer(FakeLLM({"summary": "ס", "chapters": chapters})).summarize(LESSON).chapters == [
        {"start": 0, "title": "פתיחה"}, {"start": 3725, "title": "ההוכחה"}]
    items = [{"start": "1:02:05", "category": "content", "issue": "לא מדויק"}, {"start": "nan", "issue": "בלי זמן"}]
    fb = LessonFeedbackWriter(FakeLLM({"overall": "", "items": items})).write(LESSON)
    assert [i["start"] for i in fb.items] == [3725, 0]


def test_a_quote_gets_the_time_when_it_is_really_said():
    lesson = [Segment(0, 5, "אז מה זה קוטר של גרף?"), Segment(60, 65, "אנחנו ניקח את החסם העליון,"),
              Segment(66, 70, "ונציב אותו בסכום."), Segment(900, 905, "אז מה זה קוטר של עץ?")]
    assert locate_quote("ניקח את החסם העליון ונציב אותו", 400, lesson) == 60      # goes over two lines
    assert locate_quote("אז מה זה קוטר", 800, lesson) == 900                      # said twice: the closer one
    assert locate_quote("משהו אחר... ניקח את החסם העליון", 0, lesson) == 60      # only a part of it was copied well
    assert locate_quote("מילים שלא נאמרו בשיעור הזה", 5, lesson) is None and locate_quote("", 5, lesson) is None
    items = [{"start": "8:20", "category": "content", "quote": "ונציב אותו בסכום", "issue": "לא מדויק"}]
    assert LessonFeedbackWriter(FakeLLM({"items": items})).write(lesson).items[0]["start"] == 66


# ---------- prompts ----------
def test_number_of_chapters_follows_the_length():
    assert chapter_range(5 * 60) == (1, 2)
    assert chapter_range(87 * 60) == (6, 12)      # an hour and a half: never one chapter for the last 46 minutes
    assert chapter_range(4 * 3600) == (16, 24)
    llm = FakeLLM()
    LessonSummarizer(llm).summarize(LESSON)
    assert "1:26:49" in llm.prompts[0] and "6 עד 12 פרקים" in llm.prompts[0]


def test_prompts_name_the_course_only_when_it_is_known():
    for writer in (lambda llm, **kw: LessonSummarizer(llm).summarize(LESSON, **kw),
                   lambda llm, **kw: LessonFeedbackWriter(llm).write(LESSON, **kw)):
        llm = FakeLLM()
        writer(llm, course="הסתברות {1}")
        writer(llm)
        assert "הסתברות {1}" in llm.prompts[0] and "בקורס" not in llm.prompts[1].split("התמלול:")[0]


# ---------- terms for the transcription ----------
def test_course_terms_are_cleaned():
    answer = {"terms": ["מאורע", " חסם איחוד ", "מאורע", "", 5, "קובariance", "מקדם συσχέτιση", "Markov chain", "א" * 60, None]}
    assert CourseTermsWriter(FakeLLM(answer)).write("הסתברות", "גרפים") == ["מאורע", "חסם איחוד", "Markov chain"]
    assert CourseTermsWriter(FakeLLM({"terms": "לא רשימה"})).write("הסתברות") == []


def _process(db, tmp_path, course_id, terms_writer):
    recs = RecordingService(db, FileStore(str(tmp_path / "files")))
    rec = recs.create(course_id, "שיעור", "a.mp4", "video/mp4", FileStorage(io.BytesIO(b"x"), "a.mp4"))
    transcriber, llm = FakeTranscriber(), FakeLLM()
    done = recs.process(rec.id, transcriber, LessonSummarizer(llm), terms_writer=terms_writer)
    return done, transcriber.hint, llm


def test_the_transcriber_gets_the_terms_of_the_course(db, people, tmp_path):
    writer_llm = FakeLLM({"terms": ["מאורע", "UML"]})
    done, hint, llm = _process(db, tmp_path, people["course"].id, CourseTermsWriter(writer_llm))
    assert done.status == "ready" and hint.course == "מבוא להנדסת תוכנה"
    assert hint.terms[0] == "מאורע" and "composition" in hint.terms and hint.terms.count("UML") == 1
    assert "מבוא להנדסת תוכנה" in writer_llm.prompts[0]
    assert "מבוא להנדסת תוכנה" in llm.prompts[0]  # and the summary knows the course too


def test_no_terms_from_the_ai_is_not_a_failure(db, people, tmp_path):
    done, hint, _ = _process(db, tmp_path, people["course"].id, CourseTermsWriter(FakeLLM(fail=True)))
    assert done.status == "ready" and hint.terms == DEFAULT_TERMS


def test_gemini_gets_the_terms_and_whisper_a_short_sentence(tmp_path):
    seen = []

    class Recorder(GeminiTranscriber):
        def _request(self, audio, terms):
            seen.append(terms)
            return [], ""

    class NoFfmpeg:
        def compress(self, media, out):
            return media

    hint = LessonHint("הסתברות", tuple(f"מונח{i}" for i in range(80)))
    t = Recorder("key", extractor=NoFfmpeg())
    t.transcribe("a.wav", hint=hint)
    t.transcribe("a.wav")
    assert seen == [hint.terms, DEFAULT_TERMS]
    assert "הסתברות" in hint.sentence() and "מונח0" in hint.sentence()
    assert len(hint.sentence()) < 500  # Whisper reads only the end of a long opening sentence


# ---------- a summary or feedback from the weak model ----------
class WeakLLM(FakeLLM):
    weak = True


def test_a_weak_summary_is_marked_and_can_be_written_again(app, client):
    conn = connect(app.config["DATABASE"])
    lecturer = UserService(conn).create("lect@test.ac.il", "ד״ר מרצה", "lecturer")
    student = UserService(conn).create("s1@test.ac.il", "סטודנט אחד", "student")
    course = CourseService(conn).create("מבוא להנדסת תוכנה", "7036")
    EnrollmentService(conn).enroll_many(course.id, [lecturer, student])
    recs = RecordingService(conn, FileStore(app.config["UPLOAD_DIR"]))
    rec = recs.create(course.id, "שיעור", "a.mp4", "video/mp4", FileStorage(io.BytesIO(b"x"), "a.mp4"))
    recs.process(rec.id, FakeTranscriber(), LessonSummarizer(WeakLLM()))
    recs.set_published(rec.id, True)
    url = f"/recordings/{rec.id}/summary"

    login(client, student.id)
    assert url not in client.get(f"/recordings/{rec.id}").get_data(as_text=True)
    client.post(url)
    assert recs.get(rec.id).status == "ready"  # only someone who manages the course may ask
    login(client, lecturer.id)
    assert url in client.get(f"/recordings/{rec.id}").get_data(as_text=True)
    assert client.post(url).status_code == 302 and recs.get(rec.id).status == "summarizing"

    transcriber = FakeTranscriber()
    done = recs.process(rec.id, transcriber, LessonSummarizer(FakeLLM()))
    assert done.status == "ready" and not done.summary_weak and transcriber.calls == 0  # only the summary was written again
    assert url not in client.get(f"/recordings/{rec.id}").get_data(as_text=True)
    with pytest.raises(ValidationError):
        recs.rewrite_summary(rec.id)  # a good summary, maybe already edited by hand, isn't replaced


def test_weak_feedback_can_be_asked_for_again(db, people, tmp_path):
    recs = RecordingService(db, FileStore(str(tmp_path / "files")))
    rec = recs.create(people["course"].id, "שיעור", "a.mp4", "video/mp4", FileStorage(io.BytesIO(b"x"), "a.mp4"))
    recs.process(rec.id, FakeTranscriber(), LessonSummarizer(FakeLLM()))
    answer = {"overall": "טוב", "items": []}
    recs.request_feedback(rec.id)
    assert recs.write_feedback(rec.id, LessonFeedbackWriter(WeakLLM(answer))).can_request_feedback
    recs.request_feedback(rec.id)
    assert not recs.write_feedback(rec.id, LessonFeedbackWriter(FakeLLM(answer))).can_request_feedback


# ---------- the background jobs ----------
def _until(condition, seconds=5):
    """Wait for something that another thread does."""
    end = time.time() + seconds
    while not condition() and time.time() < end:
        time.sleep(0.01)
    return condition()


def test_feedback_that_waits_for_a_model_does_not_hold_up_a_recording(app):
    conn = connect(app.config["DATABASE"])
    files = FileStore(app.config["UPLOAD_DIR"])
    recs, course = RecordingService(conn, files), CourseService(conn).create("מבוא להנדסת תוכנה", "7036")
    ids = [recs.create(course.id, "שיעור", "a.mp4", "video/mp4", FileStorage(io.BytesIO(b"x"), "a.mp4")).id for _ in range(2)]
    for rid in ids:
        recs.process(rid, FakeTranscriber(), LessonSummarizer(WeakLLM()))
    recs.request_feedback(ids[0])
    recs.rewrite_summary(ids[1])
    model_is_free = threading.Event()

    class BusyForFeedback(FakeLLM):
        def generate_json(self, prompt):
            if "משוב אישי" in prompt:
                model_is_free.wait(10)
            return super().generate_json(prompt)

    BackgroundJobRunner(app.config["DATABASE"], files, FakeTranscriber(), lambda **options: BusyForFeedback()).start()
    try:  # both jobs were left from before, so start() queues them
        assert _until(lambda: recs.get(ids[1]).status == "ready" and not recs.get(ids[1]).summary_weak)
        assert recs.get(ids[0]).feedback_status == "pending"
    finally:
        model_is_free.set()
    assert _until(lambda: recs.get(ids[0]).feedback_status == "ready")


# ---------- formulas inside Hebrew ----------
def _isolated(text):
    """The parts of the text that are shown left to right."""
    return re.findall(r'<bdi dir="ltr"[^>]*>(.*?)</bdi>', str(isolate_formulas(text)))


@pytest.mark.parametrize("text, parts", [
    ("נכון ש-1+x <= e^x לכל x ממשי", ["1+x &lt;= e^x"]),
    ("באי-השוויון (a-x)/(b-x) ≤ a/b (עבור a ≤ b ו-0 ≤ x < b) כדי", ["(a-x)/(b-x) ≤ a/b", "a ≤ b", "0 ≤ x &lt; b"]),
    ("ב-2^t דרכים", ["2^t"]),
    ("עבור p = -2/α.", ["p = -2/α"]),
    ("חסם איחוד (union bound) חוסם", ["union bound"]),
    ("כתוב ב-C++, לא ב-C#!", ["C++", "C#"]),
    ("בונים m! ואז (a-m)! במונה", ["m!", "(a-m)!"]),
    ("הקובץ .env נשאר", [".env"]),
    ("הפונקציה f(x) רציפה", ["f(x)"]),
])
def test_formulas_are_shown_left_to_right(text, parts):
    assert _isolated(text) == parts


@pytest.mark.parametrize("text", [
    "שיעור על UML בלבד", "בשנת 2026", "בין 10:00 - 12:00", "בעמודים 5, 10, 15", "כ-50% מהכיתה", "בלי שום דבר מיוחד", "",
])
def test_plain_words_and_numbers_are_left_alone(text):
    assert str(isolate_formulas(text)) == text


def test_isolating_formulas_keeps_the_text_safe_and_whole():
    text = "תגית <script>x</script> ו-a<b\nשורה שנייה: x = 1"
    html = str(isolate_formulas(text))
    assert "<script>" not in html and "\n" in html
    assert unescape(re.sub(r"</?bdi[^>]*>", "", html)) == text
    assert str(isolate_formulas(None)) == ""


def test_only_a_short_formula_must_stay_on_one_line():
    assert 'class="one-line">a ≤ b<' in str(isolate_formulas("מתקיים a ≤ b תמיד"))
    assert "one-line" not in str(isolate_formulas("הגודל הוא (n-2 choose t)*2^t*(alpha-2n+3 choose m-t) בדיוק"))


def test_provider_error_is_still_clear():
    p = _patient({m: [_ApiError(503)] * 99 for m in ("main", "second", "weak")}, patience=30)
    with pytest.raises(LLMError, match="נסה שוב"):
        p.generate_json("x")
