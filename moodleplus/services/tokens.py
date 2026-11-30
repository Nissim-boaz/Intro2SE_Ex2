"""The changing sound code of an attendance sample.

The code is derived with HMAC from the server secret, the sample id and the time window, using the server's clock
(not the clock of the computer that plays it, which may be set wrong).
It isn't stored in the DB: the server just computes it again and compares.
"""
import hashlib
import hmac
import time


class TokenClock:
    """Splits time into fixed windows (4 seconds by default). Tests replace now() with a fake clock."""

    def __init__(self, window_seconds: int = 4):
        self.window_seconds = window_seconds

    def now(self) -> float:
        return time.time()

    def window(self, at: float | None = None) -> int:
        """The number of the window that `at` (default: now) falls in."""
        return int((self.now() if at is None else at) // self.window_seconds)

    def seconds_left(self, at: float | None = None) -> float:
        """Seconds until the current window ends."""
        at = self.now() if at is None else at
        return self.window_seconds - (at % self.window_seconds)


class AudioTokenService:
    """A 12-bit code played as 4 symbols (3 bits each) plus a check symbol.

    The code changes every window (4 seconds). The current window and the one before it are accepted,
    so a code stays valid for at most 8 seconds from when it started playing. That is enough
    for decoding on a phone (about 2 seconds) and for a slow network, and too short to record it,
    send it on WhatsApp and play it again.
    """

    purpose = "audio"
    BITS = 12
    SYMBOLS = 4
    ALPHABET = 8
    ACCEPTED_WINDOWS = 2

    def __init__(self, secret: str, clock: TokenClock):
        self.secret = secret.encode()
        self.clock = clock

    def _digest(self, sample_id: int, window: int) -> bytes:
        """HMAC-SHA256 of "audio:<sample>:<window>" with the server secret."""
        msg = f"{self.purpose}:{sample_id}:{window}".encode()
        return hmac.new(self.secret, msg, hashlib.sha256).digest()

    @property
    def max_age_seconds(self) -> int:
        """How long a code is accepted, at most."""
        return self.ACCEPTED_WINDOWS * self.clock.window_seconds

    def code(self, sample_id: int, window: int | None = None) -> int:
        """The 12-bit code of a sample in a window: the first 2 bytes of the HMAC, cut to 12 bits."""
        window = self.clock.window() if window is None else window
        return int.from_bytes(self._digest(sample_id, window)[:2], "big") % (1 << self.BITS)

    @classmethod
    def symbols(cls, code: int) -> list[int]:
        """Split the code into 4 data symbols of 3 bits (high bits first), then a check symbol (their sum mod 8).
        Example: code 0b101_011_000_111 -> [5, 3, 0, 7, 7].
        """
        data = [(code >> (3 * (cls.SYMBOLS - 1 - i))) & 7 for i in range(cls.SYMBOLS)]
        return data + [sum(data) % cls.ALPHABET]

    @classmethod
    def decode(cls, symbols: list[int]) -> int | None:
        """The reverse of symbols(). Returns None if there aren't 5 symbols in 0..7 or the check symbol doesn't match."""
        if len(symbols) != cls.SYMBOLS + 1 or any(not 0 <= s < cls.ALPHABET for s in symbols):
            return None
        *data, check = symbols
        if sum(data) % cls.ALPHABET != check:
            return None
        code = 0
        for s in data:
            code = (code << 3) | s
        return code

    def verify(self, sample_id: int, code, at: float | None = None) -> bool:
        """Is `code` the code of this sample in the current window or the one before it?
        compare_digest compares in constant time, so the answer time doesn't hint at the right code.
        """
        try:
            code = int(code)
        except (TypeError, ValueError):
            return False
        current = self.clock.window(at)
        return any(
            hmac.compare_digest(str(code), str(self.code(sample_id, current - back)))
            for back in range(self.ACCEPTED_WINDOWS)
        )
