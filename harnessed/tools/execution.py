import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from types import TracebackType
from typing import Self


class ToolExecutionBudget:
    def __init__(self, timeout_seconds: float | None) -> None:
        self._timer = asyncio.timeout(timeout_seconds)
        self._pause_depth = 0
        self._remaining_seconds: float | None = None
        self._finished = False

    async def __aenter__(self) -> Self:
        await self._timer.__aenter__()
        self._task = asyncio.current_task()
        self._token = _CURRENT_BUDGET.set(self)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        self._finished = True
        try:
            return await self._timer.__aexit__(exc_type, exc, traceback)
        finally:
            _CURRENT_BUDGET.reset(self._token)

    @contextmanager
    def suspended(self) -> Generator[None]:
        if self._task is asyncio.current_task():
            with self.paused():
                yield
        else:
            yield

    @contextmanager
    def paused(self) -> Generator[None]:
        self._pause()
        try:
            yield
        finally:
            self._resume()

    @property
    def _stopped(self) -> bool:
        return self._finished or self._timer.expired()

    def _pause(self) -> None:
        self._pause_depth += 1
        deadline = self._timer.when()
        if self._pause_depth > 1 or deadline is None or self._stopped:
            return
        remaining_seconds = deadline - asyncio.get_running_loop().time()
        if remaining_seconds > 0:
            self._remaining_seconds = remaining_seconds
            self._timer.reschedule(None)

    def _resume(self) -> None:
        self._pause_depth -= 1
        remaining_seconds = self._remaining_seconds
        if self._pause_depth or remaining_seconds is None:
            return
        self._remaining_seconds = None
        if not self._stopped:
            self._timer.reschedule(asyncio.get_running_loop().time() + remaining_seconds)


@contextmanager
def suspend_tool_execution() -> Generator[None]:
    budget = _CURRENT_BUDGET.get()
    if budget is None:
        yield
    else:
        with budget.suspended():
            yield


@contextmanager
def pause_calling_tool() -> Generator[None]:
    budget = _CURRENT_BUDGET.get()
    if budget is None:
        yield
    else:
        with budget.paused():
            yield


_CURRENT_BUDGET: ContextVar[ToolExecutionBudget | None] = ContextVar(
    "harnessed_tool_execution_budget", default=None
)
