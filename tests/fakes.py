from moodleplus.services.tokens import TokenClock


class FakeClock(TokenClock):
    """A clock that tests move by hand."""

    def __init__(self, start: float = 1_000_000.0, window_seconds: int = 4):
        super().__init__(window_seconds)
        self.t = start

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds
