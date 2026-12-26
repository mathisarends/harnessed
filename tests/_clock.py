import asyncio
import math
from collections.abc import Iterator
from contextlib import contextmanager

import pytest


class AdvancingClock:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._real_time = loop.time
        self._offset = 0.0

    def time(self) -> float:
        return self._real_time() + self._offset

    async def advance(self, seconds: float) -> None:
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("Clock advances must be finite and non-negative")
        self._offset += seconds
        checkpoint = asyncio.Event()
        self._loop.call_later(0, checkpoint.set)
        await checkpoint.wait()


@contextmanager
def advancing_clock() -> Iterator[AdvancingClock]:
    loop = asyncio.get_running_loop()
    clock = AdvancingClock(loop)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(loop, "time", clock.time)
        yield clock
