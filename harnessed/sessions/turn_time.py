import asyncio
from collections.abc import Generator
from contextlib import contextmanager


class TurnTime:
    def __init__(self) -> None:
        self._spent_seconds = 0.0
        self._since: float | None = None
        self._allowance_seconds: float | None = None
        self._deadline: asyncio.Timeout | None = None

    @property
    def spent_seconds(self) -> float:
        if self._since is None:
            return self._spent_seconds
        return self._spent_seconds + _now() - self._since

    def remaining_seconds(self, allowance_seconds: float | None) -> float | None:
        if allowance_seconds is None:
            return None
        return allowance_seconds - self.spent_seconds

    def restore(self, spent_seconds: float) -> None:
        self._spent_seconds = spent_seconds
        self._since = None

    def start(self, allowance_seconds: float | None, deadline: asyncio.Timeout) -> None:
        self._allowance_seconds = allowance_seconds
        self._deadline = deadline
        self._since = _now()
        self._reschedule()

    def stop(self) -> None:
        self._settle()
        self._deadline = None
        self._allowance_seconds = None

    @contextmanager
    def paused(self) -> Generator[None]:
        if self._since is None:
            yield
            return
        self._settle()
        if self._deadline is not None:
            self._deadline.reschedule(None)
        try:
            yield
        finally:
            if self._deadline is not None:
                self._since = _now()
                self._reschedule()

    def _settle(self) -> None:
        if self._since is not None:
            self._spent_seconds += _now() - self._since
            self._since = None

    def _reschedule(self) -> None:
        remaining = self.remaining_seconds(self._allowance_seconds)
        if self._deadline is not None and remaining is not None:
            self._deadline.reschedule(_now() + remaining)


def _now() -> float:
    return asyncio.get_running_loop().time()
