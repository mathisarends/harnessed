import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from types import TracebackType
from typing import Self

from harnessed.errors import SessionStateError
from harnessed.events import ToolCallFinishedEvent, ToolCallRequestedEvent
from harnessed.models import JSONValue, ToolCall, ToolResult, ToolStatus
from harnessed.sessions.log import SessionLog
from harnessed.tools import PreparedToolCall, ToolScheduling
from harnessed.tools.execution import pause_calling_tool


class ExecutionSlot:
    def __init__(self, slots: asyncio.Semaphore, locks: list[asyncio.Lock]) -> None:
        self._slots = slots
        self._locks = locks
        self._held = AsyncExitStack()
        self._transition = asyncio.Lock()
        self._waiting = 0

    async def _acquire(self) -> None:
        async with AsyncExitStack() as stack:
            for lock in self._locks:
                await stack.enter_async_context(lock)
            await stack.enter_async_context(self._slots)
            self._held = stack.pop_all()

    @asynccontextmanager
    async def active(self) -> AsyncGenerator[None, None]:
        await self._acquire()
        try:
            yield
        finally:
            await self._held.aclose()

    @asynccontextmanager
    async def waiting(self) -> AsyncGenerator[None, None]:
        async with self._transition:
            if not self._waiting:
                await self._held.aclose()
            self._waiting += 1
        try:
            yield
        finally:
            async with self._transition:
                self._waiting -= 1
                if not self._waiting:
                    await self._acquire()


class NestedCalls:
    def __init__(
        self,
        log: SessionLog,
        parent_id: str,
        *,
        plan: Callable[[ToolCall], PreparedToolCall],
        receipt: Callable[[PreparedToolCall, ToolResult], ToolResult],
        run: Callable[[PreparedToolCall], Awaitable[ToolResult]],
    ) -> None:
        self._log = log
        self._parent_id = parent_id
        self._plan = plan
        self._run = run
        self._receipt = receipt
        self._running: dict[asyncio.Task[ToolResult], ToolScheduling] = {}
        self._closed = False

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._closed = True
        tasks = tuple(self._running)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def call(self, name: str, arguments: Mapping[str, JSONValue]) -> ToolResult:
        if self._closed:
            raise SessionStateError("A finished tool cannot call other tools")
        call = ToolCall(name, dict(arguments))
        plan = self._plan(call)
        task = asyncio.create_task(
            self._perform(plan, self._predecessors(plan.scheduling)),
            name=f"harnessed:tool:{call.id}",
        )
        self._running[task] = plan.scheduling
        task.add_done_callback(self._running.pop)
        return await task

    def _predecessors(self, scheduling: ToolScheduling) -> tuple[asyncio.Task[ToolResult], ...]:
        if not scheduling.parallel:
            return tuple(self._running)
        keys = set(scheduling.resources)
        return tuple(
            task
            for task, earlier in self._running.items()
            if not earlier.parallel or not keys.isdisjoint(earlier.resources)
        )

    async def _perform(
        self, plan: PreparedToolCall, predecessors: tuple[asyncio.Task[ToolResult], ...]
    ) -> ToolResult:
        call = plan.call
        result = ToolResult("Tool execution cancelled", ToolStatus.CANCELLED)
        try:
            await self._log.append(ToolCallRequestedEvent(call, parent_call_id=self._parent_id))
            with pause_calling_tool():
                if predecessors:
                    await asyncio.wait(predecessors)
                result = await self._run(plan)
            return result
        finally:
            if self._log.nested_call_unfinished(call.id):
                await self._log.append(
                    ToolCallFinishedEvent(
                        call, self._receipt(plan, result), parent_call_id=self._parent_id
                    )
                )
