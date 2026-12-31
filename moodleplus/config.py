"""App settings. Everything is read from environment variables (or from the .env file)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _flag(name: str, default: str = "0") -> bool:
    """Read an on/off environment variable ("1", "true", "yes" or "on" mean on)."""
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-secret-change-me")
    DATABASE = os.environ.get("DATABASE", str(ROOT / "instance" / "moodleplus.db"))
    UPLOAD_DIR = os.environ.get("UPLOAD_DIR", str(ROOT / "instance" / "uploads"))
    MAX_CONTENT_LENGTH = 2 * 1024 * 1024 * 1024  # 2GB, for long recordings
    SESSION_COOKIE_SAMESITE = "Lax"  # blocks POSTs from other sites (basic CSRF protection)
    SESSION_COOKIE_HTTPONLY = True

    MOCK_AUTH = _flag("MOCK_AUTH", "1")
    GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "")
    ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@example.com")
    # The permanent address from outside (Tailscale Funnel). Printed when the server starts
    PUBLIC_URL = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")

    # Behind Tailscale Funnel the request reaches the Funnel over HTTPS, and the Funnel passes it to the
    # server over HTTP with X-Forwarded-Proto. ProxyFix reads that header, so Flask knows the visit is secure
    TRUST_PROXY = _flag("TRUST_PROXY", "1")

    # The sound code changes every 4 seconds and is accepted until the end of the next window (8 seconds at most)
    TOKEN_WINDOW_SECONDS = 4
    MAX_SAMPLES_PER_LESSON = 5
    DEFAULT_SAMPLE_SECONDS = 120

    GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
    # A pause between submissions in AI grading, because the free tier limits requests per minute
    AI_GRADING_DELAY = float(os.environ.get("AI_GRADING_DELAY", "4"))
    GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
    # Backup models for when the main one is busy or its free daily quota is used up, from the best to the weakest,
    # separated by commas. The last one answers almost always, and makes more mistakes
    GEMINI_FALLBACK_MODELS = [
        m.strip() for m in os.environ.get(
            "GEMINI_FALLBACK_MODELS", "gemini-helium,gemini-4-hydrogen,gemini-3.6-flash,gemini-3.5-flash-lite"
        ).split(",") if m.strip()
    ]
    # Who transcribes recordings: "gemini" (fast; Whisper is the backup) or "whisper" (the audio stays on this computer)
    TRANSCRIBER = os.environ.get("TRANSCRIBER", "gemini").strip().lower()
    GEMINI_TRANSCRIBE_MODEL = os.environ.get("GEMINI_TRANSCRIBE_MODEL", "gemini-transcribe-1")
    WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")
    MAX_RECORDING_BYTES = int(float(os.environ.get("MAX_RECORDING_GB", "8")) * 1024 ** 3)
    START_JOB_RUNNER = True


class TestConfig(Config):
    TESTING = True
    SECRET_KEY = "test-secret"
    MOCK_AUTH = True
    START_JOB_RUNNER = False
