"""Transcribing recordings. Transcriber is the interface, and WhisperTranscriber is the free local implementation."""
import subprocess
import tempfile
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Segment:
    """One line of the transcript, with its start and end in seconds."""

    start: float
    end: float
    text: str


# Terms said in English in software lessons. Whisper gets them as a hint, so it writes them correctly
# and not as broken Hebrew transliteration
DEFAULT_TERMS = (
    "UML, class diagram, sequence diagram, use case, object, class, interface, inheritance, "
    "composition, aggregation, association, polymorphism, encapsulation, abstraction, design patterns, "
    "Singleton, Factory, Observer, Strategy, MVC, API, database, SQL, Python, Java, Flask, pytest, Git, GitHub"
)


def transcription_hint(course_name: str = "", terms: str = DEFAULT_TERMS) -> str:
    """An opening sentence that Whisper continues from, so it knows the lesson is in Hebrew with English terms."""
    course = f"שיעור בקורס {course_name}. " if course_name else ""
    return f"{course}השיעור בעברית, ומונחים מקצועיים נאמרים באנגלית: {terms}."


class Transcriber(ABC):
    """Turns an audio or video file into transcript segments. Tests use a fake one."""

    @abstractmethod
    def transcribe(self, media_path: str, hint: str | None = None) -> list[Segment]:
        """hint: a short text with context and terms, which helps recognize English words correctly."""


class AudioExtractor:
    """Extracts 16kHz mono audio with ffmpeg. Whisper works faster this way, especially on video files."""

    def __init__(self, ffmpeg: str = "ffmpeg"):
        self.ffmpeg = ffmpeg

    def extract(self, media_path: str, out_dir: str) -> str:
        """Write the audio to out_dir/audio.wav and return its path. A clear RuntimeError if ffmpeg is missing or fails."""
        out = str(Path(out_dir) / "audio.wav")
        cmd = [self.ffmpeg, "-y", "-loglevel", "error", "-i", media_path, "-vn", "-ac", "1", "-ar", "16000", out]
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

    def transcribe(self, media_path: str, hint: str | None = None) -> list[Segment]:
        """Extract the audio, transcribe it, and drop empty segments. Times are rounded to 0.1 seconds."""
        with tempfile.TemporaryDirectory() as tmp:
            audio = self._read_wav(self.extractor.extract(media_path, tmp))
        segments, _info = self._load().transcribe(
            audio, language=self.language, vad_filter=True, beam_size=5,
            initial_prompt=hint or transcription_hint(),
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
