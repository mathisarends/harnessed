from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from harnessed.events import DurableEvent, ToolProgressEvent, TransientEvent
from harnessed.models import Decision, ExecutionContext, ToolCall

if TYPE_CHECKING:
    from harnessed.approvals.session import SessionApprovals
    from harnessed.runtime.inbox import SessionInbox
    from harnessed.sessions.log import SessionLog


@dataclass
class ToolContext:
    """Per-call services without access to the runtime driver."""

    call: ToolCall
    log: SessionLog
    inbox: SessionInbox
    approvals: SessionApprovals
    signal: asyncio.Event = field(default_factory=asyncio.Event)

    approval_identity: str | None = None
    execution: ExecutionContext | None = None

    @property
    def cancelled(self) -> bool:
        return self.signal.is_set()

    async def progress(self, text: str) -> None:
        await self.log.append(ToolProgressEvent(self.call.id, text))

    async def emit(self, event: DurableEvent | TransientEvent) -> None:
        await self.log.emit(event)

    async def approve(
        self,
        reason: str,
        *,
        scope: str = "tool-call",
        human: bool = False,
        timeout_seconds: float | None = None,
    ) -> bool:
        """Request approval for a step of this call.

        Set human=True to require a fresh human answer through the application
        approver or live UI, bypassing grants and automatic review.
        Raises ``ApprovalUnavailable`` when nobody can answer.
        ``timeout_seconds=None`` inherits ``Approvals(timeout_seconds=...)``. A
        finite positive value replaces the configured limit for this question. Approval waits
        do not consume the tool's execution timeout.
        """
        answer = await self.approvals.request(
            self.call,
            reason,
            scope=scope,
            human=human,
            timeout_seconds=timeout_seconds,
            identity=self.approval_identity,
            execution=self.execution,
        )
        return answer is Decision.ALLOW


class ToolContexts(Protocol):
    def create(self, call: ToolCall) -> ToolContext:
        """Bind the call to its session log, inbox and approval services."""
        ...


@dataclass(frozen=True)
class BoundToolContexts:
    log: SessionLog
    inbox: SessionInbox
    approvals: SessionApprovals

    def create(self, call: ToolCall) -> ToolContext:
        return ToolContext(call, self.log, self.inbox, self.approvals)
