"""Transcribing audio. Transcriber is the interface. GeminiTranscriber is the fast one, WhisperTranscriber runs on this
computer, and FallbackTranscriber uses the second when the first can't answer. Long recordings are split into short
parts before they get here (see long_transcription.py)."""
import logging
import subprocess
import tempfile
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Segment:
    """One line of the transcript, with its start and end in seconds."""

    start: float
    end: float
    text: str


# Terms said in English in software lessons. The transcriber gets them, so it writes them correctly
# and not as broken Hebrew transliteration
DEFAULT_TERMS = tuple(
    "UML, class diagram, sequence diagram, use case, object, class, interface, inheritance, "
    "composition, aggregation, association, polymorphism, encapsulation, abstraction, design patterns, "
    "Singleton, Factory, Observer, Strategy, MVC, API, database, SQL, Python, Java, Flask, pytest, Git, GitHub".split(", ")
)


@dataclass(frozen=True)
class LessonHint:
    """What the transcriber is told about the lesson, so it recognizes the words that are said in it."""

    course: str = ""
    terms: tuple[str, ...] = DEFAULT_TERMS

    def sentence(self, max_terms: int = 33) -> str:
        """An opening sentence that Whisper continues from. Short, because Whisper drops the beginning of a long one."""
        course = f"שיעור בקורס {self.course}. " if self.course else ""
        return f"{course}השיעור בעברית, עם מונחים מקצועיים: {', '.join(self.terms[:max_terms])}."


class Transcriber(ABC):
    """Turns an audio or video file into transcript segments. Tests use a fake one."""

    parallel = 1  # how many parts of a long recording may be transcribed at the same time

    @abstractmethod
    def transcribe(self, media_path: str, hint: LessonHint | None = None) -> list[Segment]:
        """hint: the course and its terms, which help recognize professional words correctly."""


class AudioExtractor:
    """Extracts 16kHz mono audio with ffmpeg: a wav to split and transcribe, or a small ogg to send over the network."""

    def __init__(self, ffmpeg: str = "ffmpeg"):
        self.ffmpeg = ffmpeg

    def extract(self, media_path: str, out_dir: str) -> str:
        """Write the audio to out_dir/audio.wav and return its path. A clear RuntimeError if ffmpeg is missing or fails."""
        return self._convert(media_path, str(Path(out_dir) / "audio.wav"))

    def compress(self, media_path: str, out_dir: str) -> str:
        """Write the audio to out_dir/audio.ogg (about 1.2 MB for 5 minutes) and return its path."""
        return self._convert(media_path, str(Path(out_dir) / "audio.ogg"), "-c:a", "libopus", "-b:a", "32k")

    def _convert(self, media_path: str, out: str, *codec: str) -> str:
        cmd = [self.ffmpeg, "-nostdin", "-y", "-loglevel", "error", "-i", media_path,
               "-vn", "-ac", "1", "-ar", "16000", *codec, out]
        try:
            subprocess.run(cmd, check=True, capture_output=True)
        except FileNotFoundError:
            raise RuntimeError("ffmpeg לא מותקן במחשב")
        except subprocess.CalledProcessError as err:
            raise RuntimeError("ffmpeg לא הצליח לקרוא את הקובץ: " + err.stderr.decode(errors="replace")[-300:])
        return out


class WhisperTranscriber(Transcriber):
    """Transcription with faster-whisper on this computer. The model loads on first use."""

    def __init__(self, model_size: str = "small", language: str = "he", extractor: AudioExtractor | None = None):
        self.model_size = model_size
        self.language = language
        self.extractor = extractor or AudioExtractor()
        self._model = None

    def _load(self):
        """Load the Whisper model once and keep it."""
        if self._model is None:
            from faster_whisper import WhisperModel

            # int8 on the CPU: fast enough on a laptop, and no GPU needed
            self._model = WhisperModel(self.model_size, device="cpu", compute_type="int8")
        return self._model

    def transcribe(self, media_path: str, hint: LessonHint | None = None) -> list[Segment]:
        """Extract the audio, transcribe it, and drop empty segments. Times are rounded to 0.1 seconds."""
        with tempfile.TemporaryDirectory() as tmp:
            audio = self._read_wav(self.extractor.extract(media_path, tmp))
        segments, _info = self._load().transcribe(
            audio, language=self.language, vad_filter=True, beam_size=5,
            initial_prompt=(hint or LessonHint()).sentence(),
        )
        return [Segment(round(s.start, 1), round(s.end, 1), s.text.strip()) for s in segments if s.text.strip()]

    @staticmethod
    def _read_wav(path: str):
        """Read the wav that ffmpeg made into a numpy array of floats between -1 and 1.

        faster-whisper gets an array and not a path, so we don't depend on the av library
        (its new version doesn't work with faster-whisper).
        """
        import wave

        import numpy as np

        with wave.open(path, "rb") as w:
            frames = w.readframes(w.getnframes())
        return np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0


@dataclass(frozen=True)
class Word:
    """One spoken word, with its start and end in seconds."""

    start: float
    end: float
    text: str


def group_words(words: list[Word], pause: float = 1.0, max_seconds: float = 15.0, min_seconds: float = 4.0) -> list[Segment]:
    """Join words into transcript lines. A line ends at a pause, at the end of a sentence (once the line
    is min_seconds long), or when it reaches max_seconds."""
    segments: list[Segment] = []
    line: list[Word] = []

    def close():
        if line:
            segments.append(Segment(round(line[0].start, 1), round(line[-1].end, 1), " ".join(w.text for w in line)))
            line.clear()

    for word in words:
        if line and (word.start - line[-1].end >= pause or word.end - line[0].start > max_seconds):
            close()
        line.append(word)
        if word.text.endswith((".", "?", "!")) and word.end - line[0].start >= min_seconds:
            close()
    close()
    return segments


class BadTranscript(RuntimeError):
    """The model answered, but the answer can't be right (times that jump back, or far too many words)."""


def check_words(words: list[Word], text: str, max_words_per_minute: int = 400) -> None:
    """Refuse an answer that can't be a transcript of the audio. Seen in practice: a part of the text repeated,
    with times that go back to the beginning."""
    if text.strip() and not words:
        raise BadTranscript("התמלול הגיע בלי זמנים")
    for before, after in zip(words, words[1:]):
        if after.start < before.start - 1:
            raise BadTranscript("הזמנים בתמלול לא בסדר עולה")
    if len(words) > 50 and len(words) > max_words_per_minute * max(w.end for w in words) / 60:
        raise BadTranscript("בתמלול יש יותר מילים ממה שאפשר לומר בזמן הזה")


class GeminiTranscriber(Transcriber):
    """Transcription with Google's speech model. Five minutes of audio come back in about 15 seconds.

    The free tier is sometimes overloaded (503) or limited per minute (429), so a request is tried again with growing
    waits. After a full round of failures the model counts as down for DOWN_SECONDS: until then the next parts get one
    try only, so a long recording moves on to the backup quickly.
    """

    parallel = 4
    DELAYS = (2, 5, 10, 20, 30, 45, 60)
    QUOTA_DELAY = 30            # the limit is per minute, so a shorter wait doesn't help
    DOWN_SECONDS = 600
    PERMANENT = (400, 401, 403, 404, 422)  # a bad key or a model that doesn't exist: trying again won't help

    def __init__(self, api_key: str, model: str = "gemini-transcribe-1",
                 language: str = "he-IL", timeout_seconds: int = 90, extractor: AudioExtractor | None = None,
                 sleep=time.sleep, clock=time.monotonic):
        self.api_key = api_key
        self.model = model
        self.language = language
        self.timeout_seconds = timeout_seconds
        self.extractor = extractor or AudioExtractor()
        self.sleep = sleep
        self.clock = clock
        self._down_until = 0.0

    def transcribe(self, media_path: str, hint: LessonHint | None = None) -> list[Segment]:
        """Send the audio with the lesson's terms, and join the words into lines."""
        with tempfile.TemporaryDirectory() as tmp:
            audio = self.extractor.compress(media_path, tmp)
            return group_words(self._request_with_retries(audio, (hint or LessonHint()).terms))

    def _request_with_retries(self, audio: str, terms: tuple[str, ...]) -> list[Word]:
        delays = () if self.clock() < self._down_until else self.DELAYS
        for delay in (*delays, None):
            try:
                words, text = self._request(audio, terms)
                check_words(words, text)
                self._down_until = 0.0
                return words
            except Exception as err:
                code = self._code(err)
                if code in self.PERMANENT:
                    raise
                if delay is None:
                    self._down_until = self.clock() + self.DOWN_SECONDS
                    raise
                log.warning("transcription try failed (%s), trying again", code or type(err).__name__)
                self.sleep(max(delay, self.QUOTA_DELAY) if code == 429 else delay)
        raise AssertionError("unreachable")

    @staticmethod
    def _code(err: Exception) -> int | None:
        """The HTTP status of an API error. The library uses different names for it in different parts."""
        for name in ("status_code", "code"):
            if isinstance(getattr(err, name, None), int):
                return getattr(err, name)
        return None

    def _request(self, audio: str, terms: tuple[str, ...]) -> tuple[list[Word], str]:
        """One request: upload the audio, transcribe it, and delete the upload. Returns the words and the whole text."""
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self.api_key, http_options=types.HttpOptions(
            api_version="v1beta",  # the model isn't available in the default version
            timeout=self.timeout_seconds * 1000,
            retry_options=types.HttpRetryOptions(attempts=1),  # we retry ourselves, with a limit on the waiting
        ))
        uploaded = client.files.upload(file=audio, config={"mime_type": "audio/ogg"})
        try:
            answer = client.interactions.create(
                model=self.model,
                store=False,
                timeout=self.timeout_seconds,
                input=[{"type": "audio", "uri": uploaded.uri, "mime_type": "audio/ogg"}],
                generation_config={"transcription_config": {
                    "language_codes": [self.language],
                    "custom_vocabulary": list(terms),
                    "mode": {"type": "verbatim", "timestamp_granularities": ["word"]},
                }},
            )
            if answer.status != "completed":
                raise RuntimeError(f"התמלול לא הושלם ({answer.status})")
            return self._words(answer), answer.output_text or ""
        finally:
            try:
                client.files.delete(name=uploaded.name)
            except Exception:  # Google deletes it by itself after 48 hours
                log.warning("could not delete an uploaded audio part")

    @staticmethod
    def _words(answer) -> list[Word]:
        """The words with their times. Offsets arrive as text, like "12.340s"."""
        words = []
        for step in answer.steps or []:
            if step.type != "model_output":
                continue
            for content in step.content or []:
                for a in getattr(content, "annotations", None) or []:
                    if getattr(a, "type", "") == "word_info" and a.start_offset and a.end_offset and (a.text or "").strip():
                        words.append(Word(float(a.start_offset.rstrip("s")), float(a.end_offset.rstrip("s")), a.text.strip()))
        return words


class FallbackTranscriber(Transcriber):
    """Uses `primary`, and when it fails transcribes the same audio with `backup`.
    The backup works on one part at a time, because Whisper already uses all the processor cores."""

    def __init__(self, primary: Transcriber, backup: Transcriber):
        self.primary = primary
        self.backup = backup
        self.parallel = primary.parallel
        self._one_at_a_time = threading.Lock()

    def transcribe(self, media_path: str, hint: LessonHint | None = None) -> list[Segment]:
        try:
            return self.primary.transcribe(media_path, hint=hint)
        except Exception:
            log.exception("the main transcription failed, using the backup")
            with self._one_at_a_time:
                return self.backup.transcribe(media_path, hint=hint)


def build_transcriber(config) -> Transcriber:
    """The transcriber the settings ask for: Gemini with Whisper as a backup, or only Whisper."""
    whisper = WhisperTranscriber(config["WHISPER_MODEL"])
    if config["TRANSCRIBER"] != "gemini" or not config["GEMINI_API_KEY"]:
        return whisper
    return FallbackTranscriber(GeminiTranscriber(config["GEMINI_API_KEY"], config["GEMINI_TRANSCRIBE_MODEL"]), whisper)
