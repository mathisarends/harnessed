import asyncio
import math


class QuietPeriod:
    def __init__(self, quiet_seconds: float, *, limit_seconds: float = math.inf) -> None:
        self._quiet_seconds = quiet_seconds
        self._limit_seconds = limit_seconds
        self._limit_at = math.inf
        self._timer: asyncio.TimerHandle | None = None
        self._expired = asyncio.Event()

    @property
    def active(self) -> bool:
        return self._timer is not None

    def restart(self) -> None:
        loop = asyncio.get_running_loop()
        now = loop.time()
        if self._timer is None:
            self._limit_at = now + self._limit_seconds
        else:
            self._timer.cancel()
        due_at = min(now + self._quiet_seconds, self._limit_at)
        self._timer = loop.call_at(due_at, self._expire)

    async def wait(self) -> None:
        await self._expired.wait()
        self._expired.clear()

    def _expire(self) -> None:
        self._timer = None
        self._expired.set()
