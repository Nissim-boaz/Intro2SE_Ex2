"""An LLM layer that makes it easy to switch providers, and the lesson summary and feedback written from a transcript.

The prompts are in Hebrew on purpose: the answers are shown to Hebrew-speaking users."""
import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from .transcription import Segment


class LLMError(RuntimeError):
    """The model couldn't give a usable answer. The message is shown to the user."""

    pass


class LLMProvider(ABC):
    """Any model that turns a prompt into JSON. Tests use a fake one."""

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
    """

    RETRYABLE = (429, 500, 503, 504)
    OVERLOADED = (429, 503, 504)
    BUSY_COOLDOWN_SECONDS = 300

    def __init__(self, api_key: str, model: str, fallbacks: list[str] | None = None,
                 attempts: int = 2, timeout_seconds: int = 180, backoff_seconds: float = 4,
                 busy_until: dict[str, float] | None = None, clock=None):
        if not api_key:
            raise LLMError("לא הוגדר GEMINI_API_KEY בקובץ .env, ולכן אין סיכום")
        import time

        self.api_key = api_key
        self.models = [model] + [m for m in (fallbacks or []) if m and m != model]
        self.attempts = attempts
        self.timeout_seconds = timeout_seconds
        self.backoff_seconds = backoff_seconds
        self.busy_until = _BUSY_UNTIL if busy_until is None else busy_until
        self.clock = clock or time.monotonic

    def generate_json(self, prompt: str, files: list[tuple[str, bytes]] | None = None) -> dict:
        """files: files the model should see itself, as (mime, bytes). A scanned PDF or a diagram image, for example.

            order the models: the ones not marked busy first (main, then fallbacks), the busy ones last
            for each model:
                try up to `attempts` times:
                    success -> return the JSON (and the model is no longer busy)
                    overloaded, and another model is left -> mark it busy, move to the next one now
                    an error that won't go away (e.g. no such model) -> move to the next model
                    otherwise wait a little longer each time and try again
            all failed -> LLMError
        """
        import time

        last_error = None
        order = self._order()
        for i, model in enumerate(order):
            is_last = i == len(order) - 1
            for attempt in range(self.attempts):
                try:
                    result = parse_json(self._call(model, prompt, files))
                    self.busy_until.pop(model, None)
                    return result
                except Exception as err:
                    last_error = err
                    if self._overloaded(err):
                        self.busy_until[model] = self.clock() + self.BUSY_COOLDOWN_SECONDS
                        if not is_last:
                            break  # don't wait for a busy model while another one may answer now
                    if not self._retryable(err):
                        break  # a model that doesn't exist, for example: no point retrying, move to the next
                    if attempt + 1 < self.attempts:
                        time.sleep(self.backoff_seconds * (attempt + 1))
        raise LLMError(f"Gemini לא ענה כרגע. נסה שוב בעוד כמה דקות ({last_error})")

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

    def _call(self, model: str, prompt: str, files: list[tuple[str, bytes]] | None = None) -> str:
        """One request to one model. Returns the answer's text."""
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self.api_key,
                              http_options=types.HttpOptions(timeout=self.timeout_seconds * 1000))
        resp = client.models.generate_content(
            model=model,
            contents=[prompt] + [types.Part.from_bytes(data=data, mime_type=mime) for mime, data in (files or [])],
            config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.3),
        )
        return resp.text or ""

    @classmethod
    def _retryable(cls, err: Exception) -> bool:
        """Errors worth trying again: busy or rate-limited, a timeout, or JSON that didn't parse."""
        if isinstance(err, LLMError):  # invalid JSON: the next try may work
            return True
        return getattr(err, "code", None) in cls.RETRYABLE or cls._timed_out(err)


def parse_json(text: str) -> dict:
    """Decode JSON even if the model wrapped it in ```json, or added text around the object."""
    cleaned = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if match:
            return json.loads(match.group(0))
        raise LLMError("התשובה מהמודל לא הייתה JSON תקין")


@dataclass
class LessonSummary:
    """The lesson summary: a few sentences, key points and chapters."""

    summary: str
    key_points: list[str] = field(default_factory=list)
    chapters: list[dict] = field(default_factory=list)  # [{"start": seconds, "title": str}]


def fmt_time(seconds: float) -> str:
    """Seconds as m:ss, or h:mm:ss from an hour up."""
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class LessonSummarizer:
    """Writes the lesson summary from the transcript."""

    PROMPT = """אתה עוזר הוראה בקורס אוניברסיטאי. לפניך תמלול של שיעור, שורה לכל קטע, עם זמן התחלה בשניות.
התמלול נעשה אוטומטית ועלול להכיל שגיאות. מונחים טכניים באנגלית השאר באנגלית.

החזר JSON בלבד, במבנה הזה:
{{
  "summary": "סיכום של 3 עד 5 משפטים בעברית",
  "key_points": ["נקודת מפתח", "..."],
  "chapters": [{{"start": 0, "title": "כותרת קצרה"}}, "..."]
}}

כללים:
- 4 עד 8 נקודות מפתח, כל אחת משפט אחד.
- ראשי פרקים לפי שינוי נושא, בערך פרק לכל 5 עד 15 דקות. הפרק הראשון מתחיל ב-0.
- start הוא מספר שניות שלקוח מהתמלול, בסדר עולה.
- כתוב בעברית טבעית וקצרה.

התמלול:
{transcript}
"""

    def __init__(self, provider: LLMProvider, max_chars: int = 400_000):
        self.provider = provider
        self.max_chars = max_chars

    @staticmethod
    def format_transcript(segments: list[Segment]) -> str:
        """The transcript as the prompt gets it: "[seconds] text" on each line."""
        return "\n".join(f"[{int(s.start)}] {s.text}" for s in segments)

    def summarize(self, segments: list[Segment]) -> LessonSummary:
        """Ask the model for a summary, then clean up its answer."""
        if not segments:
            return LessonSummary("לא זוהה דיבור בהקלטה.")
        transcript = self.format_transcript(segments)[: self.max_chars]
        data = self.provider.generate_json(self.PROMPT.format(transcript=transcript))
        duration = segments[-1].end
        return LessonSummary(
            summary=str(data.get("summary", "")).strip(),
            key_points=[str(p).strip() for p in data.get("key_points", []) if str(p).strip()],
            chapters=self._clean_chapters(data.get("chapters", []), duration),
        )

    @staticmethod
    def _clean_chapters(raw, duration: float) -> list[dict]:
        """Keep chapters with a title and a start inside the recording, sorted by time, one per start time."""
        chapters = []
        for ch in raw if isinstance(raw, list) else []:
            if not isinstance(ch, dict):
                continue
            try:
                start = float(ch.get("start", 0))
            except (TypeError, ValueError):
                continue
            title = str(ch.get("title", "")).strip()
            if title and 0 <= start <= duration:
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


class LessonFeedbackWriter:
    """Personal, constructive feedback for the lecturer on the lesson, from the transcript. Only the uploader sees it."""

    PROMPT = """אתה מנטור ותיק להוראה באוניברסיטה. לפניך תמלול של שיעור, שורה לכל קטע, עם זמן התחלה בשניות.
המרצה ביקש משוב אישי ובונה כדי להשתפר בשיעורים הבאים. המשוב יגיע רק אליו.

חפש:
- language: טעויות לשון בעברית, כמו התאמה במין ובמספר ("שלושה מחלקות" במקום "שלוש מחלקות"), מילים שגויות או ניסוחים שבורים.
- content: משפטים שנאמרו ושגויים מקצועית, או הסבר לא מדויק של מושג.
- clarity: הסבר מבלבל, מונח שלא הוסבר, מקום שבו דוגמה הייתה עוזרת.
- pace: קפיצות בין נושאים, חזרות מיותרות, חלק ארוך מדי.

כללים חשובים:
- התמלול נעשה אוטומטית ויש בו שגיאות זיהוי. אם משהו נראה כמו שגיאת תמלול ולא כמו מה שהמרצה אמר, התעלם ממנו.
- המרצה משלב מונחים מקצועיים באנגלית (למשל class, composition, design pattern). מערכת התמלול כותבת אותם
  לפעמים בתעתיק עברי שבור ("קלאס", "קומפוזישן"), כמילה עברית שגויה, או חותכת אותם. זו לא טעות של המרצה:
  לעולם אל תכתוב הערת לשון על מונח באנגלית, על תעתיק שלו, או על מילה שנראית כמו ניסיון לכתוב מונח כזה.
- הערת language רק כשברור שהטעות היא בעברית שהמרצה עצמו אמר, כמו התאמה במין ובמספר בין מילים עבריות.
- היה מדויק, הוגן וחם. בלי הגזמה ובלי להמציא בעיות. אם השיעור טוב, אמור את זה.
- לכל הערה: הזמן בשניות מתוך התמלול, ציטוט קצר של מה שנאמר, מה הבעיה, ואיך לומר את זה טוב יותר בפעם הבאה.
- לכל היותר 10 הערות, מהחשובה לפחות חשובה. מונחים טכניים באנגלית השאר באנגלית.

החזר JSON בלבד, במבנה הזה:
{{
  "overall": "2 עד 3 משפטים על השיעור באופן כללי",
  "strengths": ["דבר שעבד טוב", "..."],
  "items": [{{"start": 0, "category": "language", "quote": "...", "issue": "...", "suggestion": "..."}}]
}}

התמלול:
{transcript}
"""

    def __init__(self, provider: LLMProvider, max_chars: int = 400_000):
        self.provider = provider
        self.max_chars = max_chars

    def write(self, segments: list[Segment]) -> LessonFeedback:
        """Ask the model for feedback, then keep at most 6 strengths and 10 clean items."""
        if not segments:
            return LessonFeedback("לא זוהה דיבור בהקלטה, ולכן אין משוב.")
        transcript = LessonSummarizer.format_transcript(segments)[: self.max_chars]
        data = self.provider.generate_json(self.PROMPT.format(transcript=transcript))
        return LessonFeedback(
            overall=str(data.get("overall", "")).strip(),
            strengths=[str(s).strip() for s in data.get("strengths", []) if str(s).strip()][:6],
            items=self._clean_items(data.get("items"), segments[-1].end)[:10],
        )

    @staticmethod
    def _clean_items(raw, duration: float) -> list[dict]:
        """Keep only well-formed items that have an issue. The time is clamped to the recording,
        and an unknown category becomes "clarity"."""
        items = []
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict):
                continue
            issue = str(item.get("issue", "")).strip()
            if not issue:
                continue
            try:
                start = max(0, min(int(float(item.get("start", 0))), int(duration)))
            except (TypeError, ValueError):
                start = 0
            category = item.get("category") if item.get("category") in FEEDBACK_CATEGORIES else "clarity"
            items.append({
                "start": start,
                "category": category,
                "quote": str(item.get("quote", "")).strip()[:300],
                "issue": issue,
                "suggestion": str(item.get("suggestion", "")).strip(),
            })
        return items
