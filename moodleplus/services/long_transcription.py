"""Transcribing a long recording (an hour and a half, four hours) in parts of about five minutes.

Each finished part is saved right away, so after a crash or a restart only the missing parts are transcribed.
The parts are read from disk one by one, so the memory needed doesn't grow with the length of the recording.
"""
import tempfile
import wave
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .transcription import AudioExtractor, LessonHint, Segment, Transcriber


@dataclass(frozen=True)
class Chunk:
    """One part of the recording, with its start and end in seconds."""

    index: int
    start: float
    end: float


class AudioSplitter:
    """Plans where to cut the audio, and cuts it. Works on the 16kHz mono wav that AudioExtractor writes."""

    WINDOW = 0.25  # the length, in seconds, of the moments compared when looking for a quiet one

    def __init__(self, chunk_seconds: float = 300, search_seconds: float = 20, extractor: AudioExtractor | None = None):
        self.chunk_seconds = chunk_seconds
        self.search_seconds = search_seconds
        self.extractor = extractor or AudioExtractor()

    def plan(self, wav_path: str) -> list[Chunk]:
        """Parts of about chunk_seconds. Each cut is at the quietest moment near the target, so words aren't cut in half.
        The same file always gives the same plan, which is what lets an interrupted transcription continue."""
        with wave.open(wav_path, "rb") as audio:
            duration = audio.getnframes() / audio.getframerate()
            cuts = [0.0]
            while duration - cuts[-1] > self.chunk_seconds + self.search_seconds:
                cuts.append(self._quietest(audio, cuts[-1] + self.chunk_seconds))
        cuts.append(duration)
        return [Chunk(i, start, end) for i, (start, end) in enumerate(zip(cuts, cuts[1:]))]

    def _quietest(self, audio, target: float) -> float:
        """The middle of the quietest moment up to search_seconds before or after the target."""
        import numpy as np

        first = target - self.search_seconds
        samples = self._read(audio, first, target + self.search_seconds)
        size = int(self.WINDOW * audio.getframerate())
        moments = samples[: len(samples) // size * size].reshape(-1, size).astype(np.float64)
        loudness = (moments ** 2).mean(axis=1)
        return round(first + (int(loudness.argmin()) + 0.5) * self.WINDOW, 3)

    @staticmethod
    def _read(audio, start: float, end: float):
        """The samples between two times. Reads only this part of the file."""
        import numpy as np

        rate = audio.getframerate()
        audio.setpos(int(start * rate))
        return np.frombuffer(audio.readframes(int(end * rate) - int(start * rate)), dtype=np.int16)

    def cut(self, wav_path: str, chunk: Chunk, out_dir: str) -> str:
        """Write one part to its own wav file and return its path."""
        out = str(Path(out_dir) / f"part{chunk.index}.wav")
        with wave.open(wav_path, "rb") as audio, wave.open(out, "wb") as part:
            part.setparams(audio.getparams())
            part.writeframes(self._read(audio, chunk.start, chunk.end).tobytes())
        return out


class ChunkedTranscription:
    """Transcribes a long recording part by part, several at a time when the transcriber allows it."""

    def __init__(self, transcriber: Transcriber, splitter: AudioSplitter):
        self.transcriber = transcriber
        self.splitter = splitter

    def run(self, media_path: str, hint: LessonHint, saved: dict[int, tuple[float, list[Segment]]],
            on_plan: Callable[[int], None], on_part: Callable[[Chunk, list[Segment]], None]) -> list[Segment]:
        """Transcribe the parts that aren't in `saved` ({index: (start, segments)}) and return the whole transcript.

        on_plan gets the number of parts, and on_part gets each part when it is ready. Both run in the calling thread,
        so they can use its DB connection. If a part fails, the rest are cancelled and the error is raised;
        the parts that finished were already given to on_part.
        """
        with tempfile.TemporaryDirectory() as tmp:
            wav = self.splitter.extractor.extract(media_path, tmp)
            chunks = self.splitter.plan(wav)
            on_plan(len(chunks))
            # a saved part counts only if it starts at the same time as in the current plan
            done = {c.index: saved[c.index][1] for c in chunks
                    if c.index in saved and abs(saved[c.index][0] - c.start) < 0.01}
            pool = ThreadPoolExecutor(max_workers=self.transcriber.parallel, thread_name_prefix="transcribe")
            try:
                jobs = {pool.submit(self._part, wav, c, tmp, hint): c for c in chunks if c.index not in done}
                for job in as_completed(jobs):
                    done[jobs[job].index] = job.result()
                    on_part(jobs[job], job.result())
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
        return [segment for c in chunks for segment in done[c.index]]

    def _part(self, wav: str, chunk: Chunk, tmp: str, hint: LessonHint) -> list[Segment]:
        """Transcribe one part, and move its times to their place in the whole recording."""
        path = self.splitter.cut(wav, chunk, tmp)
        try:
            segments = self.transcriber.transcribe(path, hint=hint)
        finally:
            Path(path).unlink(missing_ok=True)
        return [Segment(round(s.start + chunk.start, 1), round(s.end + chunk.start, 1), s.text) for s in segments]
