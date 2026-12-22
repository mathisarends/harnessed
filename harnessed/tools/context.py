from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from harnessed.errors import SessionStateError
from harnessed.events import RecordedEvent, ToolProgressEvent, TransientEvent
from harnessed.models import Decision, ExecutionContext, JSONValue, ToolCall, ToolResult

if TYPE_CHECKING:
    from harnessed.sessions import ApprovalRequests
    from harnessed.sessions.inbox import SessionInbox
    from harnessed.sessions.log import SessionLog


class ToolCaller(Protocol):
    """Runs the tool calls that a running tool makes."""

    async def call(self, name: str, arguments: Mapping[str, JSONValue]) -> ToolResult:
        """Run one call under the policy, approvals and hooks of a direct call."""
        ...


@dataclass(frozen=True, slots=True)
class ToolContext:
    call: ToolCall
    log: SessionLog
    inbox: SessionInbox
    approvals: ApprovalRequests
    signal: asyncio.Event = field(default_factory=asyncio.Event)

    approval_identity: str | None = None
    execution: ExecutionContext | None = None
    caller: ToolCaller | None = None

    @property
    def cancelled(self) -> bool:
        return self.signal.is_set()

    async def progress(self, text: str) -> None:
        await self.log.append(ToolProgressEvent(self.call.id, text))

    async def emit(self, event: RecordedEvent | TransientEvent) -> None:
        await self.log.emit(event)

    async def call_tool(
        self, name: str, arguments: Mapping[str, JSONValue] | None = None
    ) -> ToolResult:
        if self.caller is None:
            raise SessionStateError("Only a tool that the session runs can call other tools")
        return await self.caller.call(name, arguments if arguments is not None else {})

    async def approve(
        self,
        reason: str,
        *,
        scope: str = "tool-call",
        human: bool = False,
        timeout_seconds: float | None = None,
    ) -> bool:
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


@dataclass(frozen=True, slots=True)
class BoundToolContexts:
    log: SessionLog
    inbox: SessionInbox
    approvals: ApprovalRequests

    def create(self, call: ToolCall) -> ToolContext:
        return ToolContext(call, self.log, self.inbox, self.approvals)
