from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from harnessed.events import (
    ToolExecutionFinishedEvent,
    ToolExecutionStartedEvent,
    ToolPolicyAppliedEvent,
)
from harnessed.models import Decision, ToolResult
from harnessed.sessions.log import SessionLog
from harnessed.tools import PreparedToolCall

type ExecutionEvent = (
    ToolExecutionStartedEvent | ToolExecutionFinishedEvent | ToolPolicyAppliedEvent
)


class PendingRead:
    def __init__(
        self,
        plan: PreparedToolCall,
        previous: PendingRead | None,
        attempt: Callable[[], Awaitable[tuple[ToolResult, bool]]],
    ) -> None:
        self.plan = plan
        self.registered = asyncio.Event()
        self.allowed = asyncio.Event()
        self.accepted = asyncio.Event()
        self.events: list[ExecutionEvent] = []
        self.task = asyncio.create_task(
            self._run(previous, attempt), name=f"harnessed:read:{plan.call.id}"
        )

    async def record(self, log: SessionLog, event: ExecutionEvent) -> None:
        if isinstance(event, ToolPolicyAppliedEvent) and event.decision is Decision.ALLOW:
            self.allowed.set()
        if self.accepted.is_set():
            await log.append(event)
        else:
            self.events.append(event)

    async def accept(self, log: SessionLog) -> tuple[ToolResult, bool]:
        while self.events:
            await log.append(self.events.pop(0))
        self.accepted.set()
        self.allowed.set()
        return await self.task

    async def _run(
        self,
        previous: PendingRead | None,
        attempt: Callable[[], Awaitable[tuple[ToolResult, bool]]],
    ) -> tuple[ToolResult, bool]:
        await self.registered.wait()
        if previous is not None:
            await previous.allowed.wait()
        return await attempt()
