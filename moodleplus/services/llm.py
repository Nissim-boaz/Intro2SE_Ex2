"""An LLM layer that makes it easy to switch providers, and the lesson summary and feedback written from a transcript.

The prompts are in Hebrew on purpose: the answers are shown to Hebrew-speaking users."""
import json
import logging
import math
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from .documents import Blob
from .transcription import Segment

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    """The model couldn't give a usable answer. The message is shown to the user."""

    pass


class LLMProvider(ABC):
    """Any model that turns a prompt into JSON. Tests use a fake one."""

    weak = False  # True after an answer that came from a backup model that writes much worse than the main one

    @abstractmethod
    def generate_json(self, prompt: str) -> dict:
        """Send the prompt and return the decoded JSON."""


# model -> when it may be tried first again. Shared by all providers, because the background runners build a new
# provider for each job and the next job should already know the main model is busy.
_BUSY_UNTIL: dict[str, float] = {}


class GeminiProvider(LLMProvider):
    """Google Gemini through google-genai. The key is read from .env (GEMINI_API_KEY).

    On the free tier the models are sometimes overloaded (503, 429) or don't answer in time (504, timeout).
    An overloaded model is skipped right away in favour of the next one, and is remembered as busy for
    BUSY_COOLDOWN_SECONDS, so the following requests go straight to the backup instead of waiting on it again.
    After the cooldown the main model is tried first again.

    The last model in the list is the weakest one: it almost always answers, but it writes much worse. A job that runs
    in the background can afford to wait, so with patience_seconds the other models are tried again and again, and the
    weakest is used only when that time runs out. This is the longest wait, for a whole lesson: a short text waits less,
    because the weakest model handles it well too.

    The free tier has a daily quota (our key gets 20 requests a day for gemini-3.8-flash), so there are several good
    models, the waits between the tries grow, and a model whose quota is used up isn't asked again until it is renewed.
    """

    RETRYABLE = (429, 500, 503, 504)
    OVERLOADED = (429, 503, 504)
    BUSY_COOLDOWN_SECONDS = 300
    FIRST_PAUSE_SECONDS, LONGEST_PAUSE_SECONDS = 15, 180  # between rounds of tries. Each wait is twice the one before
    CHARS_PER_SECOND = 100  # of patience: about 5 minutes for an hour of speech, and half a minute for a short clip

    def __init__(self, api_key: str, model: str, fallbacks: list[str] | None = None,
                 attempts: int = 2, timeout_seconds: int = 180, backoff_seconds: float = 4,
                 patience_seconds: float = 0, prefer_fast: bool = False,
                 busy_until: dict[str, float] | None = None, clock=None, sleep=None):
        if not api_key:
            raise LLMError("לא הוגדר GEMINI_API_KEY בקובץ .env, ולכן אין סיכום")
        import time

        self.api_key = api_key
        self.models = [model] + [m for m in (fallbacks or []) if m and m != model]
        self.weakest = self.models[-1] if len(self.models) > 1 else None
        if prefer_fast:  # for small helper requests: keeps the good models' daily quota for what people read
            self.models.reverse()
        self.attempts = attempts
        self.timeout_seconds = timeout_seconds
        self.backoff_seconds = backoff_seconds
        self.patience_seconds = patience_seconds
        self.busy_until = _BUSY_UNTIL if busy_until is None else busy_until
        self.clock = clock or time.monotonic
        self.sleep = sleep or time.sleep

    def generate_json(self, prompt: str, files: list[Blob] | None = None) -> dict:
        """files: whole files that the model should see itself. A scanned PDF or a diagram image, for example.

            with patience: first wait for one of the good models (see _wait_for_a_good_model)
            order the models: the ones not marked busy first (main, then fallbacks), the busy ones last
            for each model:
                try up to `attempts` times:
                    success -> return the JSON (and the model is no longer busy)
                    overloaded, and another model is left -> mark it busy, move to the next one now
                    an error that won't go away (e.g. no such model) -> move to the next model
                    otherwise wait a little longer each time and try again
            all failed -> LLMError
        """
        errors = {}  # the last one of each model
        order = self._order()
        patience = self.patience_seconds if files else min(self.patience_seconds, len(prompt) / self.CHARS_PER_SECOND)
        if patience:
            answer = self._wait_for_a_good_model(prompt, files, patience)
            if answer is not None:
                return answer
            order.sort(key=lambda m: m != self.weakest)  # the good models had their chance
        for i, model in enumerate(order):
            is_last = i == len(order) - 1
            for attempt in range(self.attempts):
                try:
                    return self._ask(model, prompt, files)
                except Exception as err:
                    errors[model] = err
                    if self._overloaded(err) and not is_last:
                        break  # don't wait for a busy model while another one may answer now
                    if not self._retryable(err):
                        break  # a model that doesn't exist, for example: no point retrying, move to the next
                    if attempt + 1 < self.attempts:
                        self.sleep(self.backoff_seconds * (attempt + 1))
        log.warning("no model answered: %s", {model: str(err)[:300] for model, err in errors.items()})
        raise LLMError(self._failure(list(errors.values())))

    @classmethod
    def _failure(cls, errors: list[Exception]) -> str:
        """Why no model answered, in words for the user."""
        soonest = min(cls._renewed_in(err) for err in errors)
        if soonest > 3600:  # the quota for today is used up in all of them
            return f"המכסה היומית של Gemini נגמרה. אפשר לנסות שוב בעוד {math.ceil(soonest / 3600)} שעות"
        code = getattr(errors[-1], "code", None)  # a wrong key, for example, won't be fixed by waiting
        return "Gemini לא ענה כרגע. נסה שוב בעוד כמה דקות" + (f" (שגיאה {code})" if code and code not in cls.RETRYABLE else "")

    def _wait_for_a_good_model(self, prompt: str, files, patience: float) -> dict | None:
        """Go round all the models except the weakest until one of them answers. None when patience runs out.
        Each one is asked at least once, also when the first of them took all the time and didn't answer."""
        deadline = self.clock() + patience
        # a model that was overloaded a minute ago may be free now. One that is marked for longer has no quota left today
        no_quota = self.clock() + max(patience, self.BUSY_COOLDOWN_SECONDS)
        good = [m for m in self.models if m != self.weakest and self.busy_until.get(m, 0) <= no_quota]
        pause = self.FIRST_PAUSE_SECONDS
        first_round = True
        while good and (first_round or self.clock() < deadline):
            for model in [m for m in self._order() if m in good]:
                if self.clock() >= deadline and not first_round:
                    break
                try:
                    return self._ask(model, prompt, files)
                except Exception as err:
                    log.info("%s didn't answer: %s", model, str(err)[:200])
                    if not self._retryable(err) or self._renewed_in(err) > patience:
                        good.remove(model)  # waiting won't help: no such model, or its quota for today is used up
            first_round = False
            if good and self.clock() < deadline:
                self.sleep(pause)
                pause = min(pause * 2, self.LONGEST_PAUSE_SECONDS)
        log.warning("no good model answered, using %s", self.weakest or self.models[-1])
        return None

    def _ask(self, model: str, prompt: str, files) -> dict:
        """One request to one model, as decoded JSON. Remembers a model that is overloaded, and forgets it once it answers."""
        try:
            result = parse_json(self._call(model, prompt, files))
        except Exception as err:
            if self._overloaded(err):
                self.busy_until[model] = self.clock() + max(self.BUSY_COOLDOWN_SECONDS, self._renewed_in(err))
            raise
        self.busy_until.pop(model, None)
        self.weak = model == self.weakest
        return result

    @staticmethod
    def _renewed_in(err: Exception) -> float:
        """In how many seconds a used-up quota is renewed, as Google reports it with the error. 0 if it doesn't say."""
        details = getattr(err, "details", None)
        info = details.get("error", {}).get("details", []) if isinstance(details, dict) else []
        delays = [str(d.get("retryDelay", "")) for d in info if isinstance(d, dict)]
        return max((float(d[:-1]) for d in delays if re.fullmatch(r"\d+(\.\d+)?s", d)), default=0)

    def _order(self) -> list[str]:
        """The models to try, in order: the ones not marked busy first, then the busy ones as a last resort."""
        now = self.clock()
        free = [m for m in self.models if self.busy_until.get(m, 0) <= now]
        return free + [m for m in self.models if m not in free]

    @classmethod
    def _overloaded(cls, err: Exception) -> bool:
        """The model is busy or too slow right now (as opposed to a one-off server error or bad JSON)."""
        if isinstance(err, LLMError):
            return False
        return getattr(err, "code", None) in cls.OVERLOADED or cls._timed_out(err)

    @staticmethod
    def _timed_out(err: Exception) -> bool:
        return "timeout" in type(err).__name__.lower() or "timed out" in str(err).lower()

    def _call(self, model: str, prompt: str, files: list[Blob] | None = None) -> str:
        """One request to one model. Returns the answer's text."""
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self.api_key,
                              http_options=types.HttpOptions(timeout=self.timeout_seconds * 1000))
        contents = [prompt]
        for file in files or []:  # each one after a line that says what it is
            contents += [f"{file.label}:", types.Part.from_bytes(data=file.data, mime_type=file.mime)]
        resp = client.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.3),
        )
        return resp.text or ""

    @classmethod
    def _retryable(cls, err: Exception) -> bool:
        """Errors worth trying again: busy or rate-limited, a timeout, a dropped connection, or JSON that didn't parse."""
        if isinstance(err, LLMError):  # invalid JSON: the next try may work
            return True
        return getattr(err, "code", None) in cls.RETRYABLE or cls._timed_out(err) or cls._disconnected(err)

    @staticmethod
    def _disconnected(err: Exception) -> bool:
        """The network failed. Checked by name, because google-genai uses httpx or httpx2, whichever is installed."""
        return any(base.__name__ == "TransportError" for base in type(err).__mro__)


def parse_json(text: str) -> dict:
    """Decode JSON even if the model wrapped it in ```json, added text around the object, or copied a line of code into it
    and left the backslashes as they are."""
    cleaned = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    inner = re.search(r"\{.*\}", cleaned, re.DOTALL)
    for found in (cleaned, inner.group() if inner else ""):
        escaped = re.sub(r'\\(["\\/bfnrt]|u[0-9a-fA-F]{4})?', lambda m: m.group() if m.group(1) else r"\\", found)
        for attempt in (found, escaped):
            try:
                return json.loads(attempt, strict=False)
            except json.JSONDecodeError:
                continue
    raise LLMError("התשובה מהמודל לא הייתה JSON תקין")


@dataclass
class LessonSummary:
    """The lesson summary: a few sentences, key points and chapters."""

    summary: str
    key_points: list[str] = field(default_factory=list)
    chapters: list[dict] = field(default_factory=list)  # [{"start": seconds, "title": str}]
    weak: bool = False  # written by the backup model, so it should be read more carefully


def fmt_time(seconds: float) -> str:
    """Seconds as m:ss, or h:mm:ss from an hour up."""
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def to_seconds(value) -> float | None:
    """A time that the model wrote: "12:30", "1:02:30" or a number of seconds. None if it isn't a time."""
    seconds = 0.0
    try:
        for part in str(value).strip().strip("[]").split(":"):
            seconds = seconds * 60 + float(part)
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def chapter_range(duration: float) -> tuple[int, int]:
    """How many chapters to ask for, at least and at most: one for every 7 to 15 minutes, and up to 24."""
    minutes = duration / 60
    low = max(1, math.ceil(minutes / 15))
    return low, max(low + 1, min(24, round(minutes / 7)))


def format_transcript(segments: list[Segment]) -> str:
    """The transcript as the prompts get it: "[12:30] text" on each line."""
    return "\n".join(f"[{fmt_time(s.start)}] {s.text}" for s in segments)


def _in_course(course: str) -> str:
    """How the prompts name the course, or nothing when it isn't known."""
    return f' בקורס "{course}"' if course else ""


class LessonSummarizer:
    """Writes the lesson summary from the transcript."""

    PROMPT = """אתה עוזר הוראה באוניברסיטה. לפניך תמלול של שיעור{course}, שורה לכל קטע, עם הזמן שבו הוא מתחיל.
הסיכום מיועד לסטודנטים, גם למי שלא היה בשיעור.
התמלול נעשה אוטומטית ויש בו שגיאות שמיעה, גם באותיות ובמספרים. אם מילה לא מתאימה להקשר, הבן מההקשר מה נאמר וכתוב את המונח הנכון. מונחים טכניים באנגלית השאר באנגלית.

החזר JSON בלבד, במבנה הזה:
{{
  "summary": "סיכום של 3 עד 5 משפטים בעברית",
  "key_points": ["נקודת מפתח", "..."],
  "chapters": [{{"start": "0:00", "title": "כותרת קצרה"}}, "..."]
}}

הסיכום ונקודות המפתח:
- דייק. כשמוכיחים או מחשבים משהו, כתוב בדיוק מה ובאילו תנאים. למשל "חיפוש בינארי במערך ממוין דורש O(log n) השוואות", ולא "חיפוש הוא לוגריתמי".
- כתוב רק מה שנלמד בפועל. אם משהו הוצג ולא הושלם, למשל הוכחה שנעצרה באמצע או תרגיל שנדחה, כתוב במפורש שהוא לא הושלם.
- 4 עד 8 נקודות מפתח. כל אחת היא משפט אחד, עד 30 מילים, שאפשר ללמוד ממנו משהו, ולא שם של נושא.
- אם נאמר בשיעור מה לעשות בבית, איפה להשלים חומר או מה חשוב למבחן, הוסף על זה נקודה אחרונה שמתחילה ב"להמשך:". כתוב בה רק מה שנאמר, בלי המלצות משלך.
- את summary כתוב במילים בלבד, בלי נוסחאות ובלי סימונים כמו A_ij, כך שיבין אותו גם מי שעוד לא צפה בהקלטה.
- בנקודות המפתח כתוב נוסחה רק כשהיא העיקר, קצרה ובטקסט פשוט, למשל x^2, A_ij או a ≤ b, בלי LaTeX ובלי סוגריים מסולסלים.
- כתוב על החומר ולא על מי שלימד: "הוכח ש..." ולא "המרצה מוכיח ש...". בלי שמות של סטודנטים ובלי הערות אישיות.

ראשי הפרקים:
- השיעור נמשך {duration}. חלק אותו ל-{low} עד {high} פרקים, במקומות שבהם הנושא באמת מתחלף, ואף פרק לא יימשך יותר מ-15 דקות.
- start הוא הזמן שכתוב בתחילת השורה שבה הנושא מתחיל. הפרק הראשון מתחיל ב-0:00.
- הכותרת אומרת במילים מה לומדים בפרק, כדי שאפשר יהיה למצוא לפיה את הקטע הנכון.

כתוב בעברית טבעית וקצרה.

התמלול:
{transcript}
"""

    def __init__(self, provider: LLMProvider, max_chars: int = 400_000):
        self.provider = provider
        self.max_chars = max_chars

    def summarize(self, segments: list[Segment], course: str = "") -> LessonSummary:
        """Ask the model for a summary, then clean up its answer."""
        if not segments:
            return LessonSummary("לא זוהה דיבור בהקלטה.")
        duration = segments[-1].end
        low, high = chapter_range(duration)
        data = self.provider.generate_json(self.PROMPT.format(
            course=_in_course(course), duration=fmt_time(duration), low=low, high=high,
            transcript=format_transcript(segments)[: self.max_chars]))
        return LessonSummary(
            summary=str(data.get("summary", "")).strip(),
            key_points=[str(p).strip() for p in data.get("key_points", []) if str(p).strip()],
            chapters=self._clean_chapters(data.get("chapters", []), duration),
            weak=self.provider.weak,
        )

    @staticmethod
    def _clean_chapters(raw, duration: float) -> list[dict]:
        """Keep chapters with a title and a start inside the recording, sorted by time, one per start time."""
        chapters = []
        for ch in raw if isinstance(raw, list) else []:
            if not isinstance(ch, dict):
                continue
            start = to_seconds(ch.get("start", 0))
            title = str(ch.get("title", "")).strip()
            if title and start is not None and start <= duration:
                chapters.append({"start": int(start), "title": title})
        chapters.sort(key=lambda c: c["start"])
        unique = []
        for ch in chapters:
            if not unique or ch["start"] != unique[-1]["start"]:
                unique.append(ch)
        return unique


FEEDBACK_CATEGORIES = {
    "language": "לשון",
    "content": "תוכן",
    "clarity": "בהירות",
    "pace": "קצב ומבנה",
}


@dataclass
class LessonFeedback:
    """Teaching feedback: an overall note, strengths, and items tied to a time in the lesson."""

    overall: str
    strengths: list[str] = field(default_factory=list)
    items: list[dict] = field(default_factory=list)  # [{start, category, quote, issue, suggestion}]
    weak: bool = False  # written by the backup model


def locate_quote(quote: str, near: float, segments: list[Segment]) -> float | None:
    """The time of the line where the quote is said, or None if it isn't in the transcript. If it is said more than once,
    the time closest to `near`. The models copy quotes well, but the time they give is sometimes minutes away."""
    words, times = [], []
    for s in segments:
        for word in re.findall(r"\w+", s.text):
            words.append(word)
            times.append(s.start)
    text = f" {' '.join(words)} "
    wanted = re.findall(r"\w+", quote)
    for length in range(len(wanted), max(1, min(4, len(wanted))) - 1, -1):  # the longest part of the quote that is found
        for first in range(len(wanted) - length + 1):
            part = f" {' '.join(wanted[first:first + length])} "
            found, at = [], text.find(part)
            while at >= 0:
                found.append(times[text.count(" ", 0, at)])
                at = text.find(part, at + 1)
            if found:
                return min(found, key=lambda t: abs(t - near))
    return None


class LessonFeedbackWriter:
    """Personal, constructive feedback for the lecturer on the lesson, from the transcript. Only the uploader sees it."""

    PROMPT = """אתה מנטור ותיק להוראה באוניברסיטה, ומכיר היטב את החומר. לפניך תמלול של שיעור{course}, שורה לכל קטע, עם הזמן שבו הוא מתחיל.
מי שלימד את השיעור ביקש משוב אישי ובונה, כדי להשתפר בשיעורים הבאים. אף אחד אחר לא יראה את המשוב.

קרא את השיעור כולו, ובחר את ההערות שהכי יעזרו. לפי סדר החשיבות:
- content: משהו שנאמר ושגוי מקצועית, או הגדרה, תנאי או נימוק לא מדויקים. בדוק בעצמך את הטענות, החישובים והמסקנות עד סוף השיעור.
- clarity: מקום שבו ההסבר הלך לאיבוד. סימנים לכך הם שאלות חוזרות של סטודנטים, "לא הבנתי", או תיקון של מה שכבר נכתב על הלוח.
- pace: חלק ארוך מדי, קפיצה בין נושאים, או משהו חשוב שלא נשאר לו זמן.
- language: טעות בעברית שנאמרה, כמו התאמה במין ובמספר ("שלושה מחלקות" במקום "שלוש מחלקות").

על מה לא להעיר:
- שגיאות של מערכת התמלול. היא כותבת מילה שנשמעת דומה ("לשרה" במקום "לצרה"), חותכת סוף של מילה, וכותבת מונחים באנגלית בתעתיק שבור ("קלאס", "קומפוזישן"). אם שינוי של אות או שתיים הופך את המשפט לתקין, זו שגיאת תמלול ולא טעות של המרצה.
- שם של משתנה שנראה לא נכון. אותיות שנשמעות דומה, כמו m ו-n או b ו-p, מתחלפות בתמלול כל הזמן.
- משהו שתוקן או דויק מיד אחרי שנאמר.
- לשון דיבור רגילה, בדיחה או הערת אגב.

כללים:
- לכל היותר 8 הערות, מהחשובה לפחות חשובה, ומתוכן לכל היותר 3 הערות language על טעויות ברורות. אל תמציא בעיות: אם השיעור טוב, אמור את זה והסתפק במעט הערות.
- quote: ציטוט קצר ורציף, מועתק מהתמלול. start: הזמן שכתוב בתחילת השורה של הציטוט.
- issue: מה הבעיה, במשפט או שניים. suggestion: מה לעשות או לומר בפעם הבאה. בטעות תוכן, כתוב את הניסוח הנכון.
- strengths: 2 עד 4 דברים מסוימים שעבדו בשיעור הזה, ולא מחמאות כלליות.
- לא ידוע אם את השיעור העביר גבר או העבירה אישה, ולכן נסח בלי לשון זכר או נקבה: "כדאי לכתוב" ולא "כתוב" או "כתבי", "ההסבר ברור" ולא "המרצה מסביר".
- נוסחאות בטקסט פשוט, למשל x^2, בלי LaTeX. מונחים טכניים באנגלית השאר באנגלית.
- היה מדויק, הוגן וחם.

החזר JSON בלבד, במבנה הזה:
{{
  "overall": "2 עד 3 משפטים על השיעור באופן כללי",
  "strengths": ["דבר שעבד טוב", "..."],
  "items": [{{"start": "0:00", "category": "content", "quote": "...", "issue": "...", "suggestion": "..."}}]
}}

התמלול:
{transcript}
"""

    def __init__(self, provider: LLMProvider, max_chars: int = 400_000):
        self.provider = provider
        self.max_chars = max_chars

    def write(self, segments: list[Segment], course: str = "") -> LessonFeedback:
        """Ask the model for feedback, then keep at most 6 strengths and 10 clean items."""
        if not segments:
            return LessonFeedback("לא זוהה דיבור בהקלטה, ולכן אין משוב.")
        data = self.provider.generate_json(self.PROMPT.format(
            course=_in_course(course), transcript=format_transcript(segments)[: self.max_chars]))
        return LessonFeedback(
            overall=str(data.get("overall", "")).strip(),
            strengths=[str(s).strip() for s in data.get("strengths", []) if str(s).strip()][:6],
            items=self._clean_items(data.get("items"), segments)[:10],
            weak=self.provider.weak,
        )

    @staticmethod
    def _clean_items(raw, segments: list[Segment]) -> list[dict]:
        """Keep only well-formed items that have an issue. The time is where the quote is really said, or else the one
        the model gave, clamped to the recording. An unknown category becomes "clarity"."""
        items = []
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict):
                continue
            issue = str(item.get("issue", "")).strip()
            if not issue:
                continue
            quote = str(item.get("quote", "")).strip()[:300]
            start = min(to_seconds(item.get("start", 0)) or 0, segments[-1].end)
            said = locate_quote(quote, start, segments)
            category = item.get("category") if item.get("category") in FEEDBACK_CATEGORIES else "clarity"
            items.append({
                "start": int(start if said is None else said),
                "category": category,
                "quote": quote,
                "issue": issue,
                "suggestion": str(item.get("suggestion", "")).strip(),
            })
        return items


class CourseTermsWriter:
    """Lists the professional terms that are said in a course's lessons, so the transcriber recognizes them.
    Without it "המאורע" (the event) in a probability lesson is often written as "המאורה"."""

    PROMPT = """באוניברסיטה מקליטים את השיעורים בקורס "{name}" ומתמללים אותם אוטומטית.
{description}כתוב 60 מונחים מקצועיים שאומרים בקול בשיעורים של הקורס, כדי שמערכת התמלול תכתוב אותם נכון.

- רק מונחים מקובלים שקיימים באמת, מאויתים נכון. מונח שאומרים בעברית כתוב בעברית, ומונח שאומרים באנגלית כתוב באנגלית.
- מונחים של מילה אחת או שתיים. אם המונח נאמר הרבה עם ה' הידיעה, כתוב את שתי הצורות, למשל "מחלקה" ו"המחלקה".
- מהבסיסיים ביותר, שחוזרים בכל שיעור, אל המתקדמים. בלי מילים כלליות ובלי הסברים.

החזר JSON בלבד, במבנה הזה: {{"terms": ["...", "..."]}}
"""

    def __init__(self, provider: LLMProvider, limit: int = 80):
        self.provider = provider
        self.limit = limit

    def write(self, name: str, description: str = "") -> list[str]:
        """The terms of the course, without duplicates and without anything that can't be a term."""
        about = f"תיאור הקורס: {description.strip()}\n" if description and description.strip() else ""
        raw = self.provider.generate_json(self.PROMPT.format(name=name, description=about)).get("terms")
        terms = [t.strip() for t in raw if isinstance(t, str)] if isinstance(raw, list) else []
        return list(dict.fromkeys(t for t in terms if self._usable(t)))[: self.limit]

    @staticmethod
    def _usable(term: str) -> bool:
        """Short, in Hebrew or English, and no word that mixes the two (the small models write such words sometimes)."""
        mixed = re.search(r"[א-ת][A-Za-z]|[A-Za-z][א-ת]", term)
        return 2 <= len(term) <= 40 and not mixed and bool(re.fullmatch(r"[א-תA-Za-z0-9 '\"׳״.,+#/()-]+", term))
