import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import NamedTuple

from harnessed.errors import CommitTimeout, SessionStateError
from harnessed.events import (
    ApprovalRequestedEvent,
    ApprovalResolvedEvent,
    ApprovalRevokedEvent,
    CompactionAppliedEvent,
    InboxAddedEvent,
    InboxRemovedEvent,
    ModelRequestedEvent,
    PluginValueChangedEvent,
    RecordedEvent,
    SessionControlChangedEvent,
    ToolCallFinishedEvent,
    ToolExecutionFinishedEvent,
    ToolExecutionStartedEvent,
    TurnEndedEvent,
)
from harnessed.events.unions import SESSION_EVENT_TYPES

from .checkpoint import SessionCheckpoint, StoredMessage

_BARRIERS = (
    InboxAddedEvent
    | InboxRemovedEvent
    | ModelRequestedEvent
    | ToolExecutionStartedEvent
    | ToolExecutionFinishedEvent
    | ToolCallFinishedEvent
    | TurnEndedEvent
    | SessionControlChangedEvent
    | ApprovalRequestedEvent
    | ApprovalResolvedEvent
    | ApprovalRevokedEvent
    | PluginValueChangedEvent
    | CompactionAppliedEvent
)


@dataclass(frozen=True, slots=True)
class SessionCommit:
    __hash__ = None

    session_id: str
    messages: tuple[StoredMessage, ...]
    checkpoint: SessionCheckpoint
    events: tuple[RecordedEvent, ...] = ()


type CommitHandler = Callable[[SessionCommit], Awaitable[None]]


class CommitCapture(NamedTuple):
    messages: tuple[StoredMessage, ...]
    checkpoint: SessionCheckpoint


class CommitDelivery:
    def __init__(self, handler: CommitHandler, *, timeout_seconds: float | None = None) -> None:
        self.handler = handler
        self.timeout_seconds = timeout_seconds
        self._pending: list[RecordedEvent] = []
        self._closing = False
        self._failure: BaseException | None = None
        self._delivering: asyncio.Task[object] | None = None

    @property
    def failed(self) -> bool:
        return self._failure is not None

    def check(self) -> None:
        if self._failure is not None:
            raise self._failure

    def check_reentry(self) -> None:
        task = asyncio.current_task()
        if task is not None and task is self._delivering:
            raise SessionStateError("A session store cannot write to or flush its own session")

    def record(self, event: RecordedEvent) -> bool:
        self._pending.append(event)
        return (
            self._closing or isinstance(event, _BARRIERS) or event.type not in SESSION_EVENT_TYPES
        )

    async def deliver(self, capture: Callable[[], CommitCapture]) -> bool:
        if not self._pending:
            return False
        current = capture()
        commit = SessionCommit(
            current.checkpoint.session_id,
            current.messages,
            current.checkpoint,
            events=tuple(self._pending),
        )
        await self._hand_over(commit)
        self._pending.clear()
        return True

    def close(self) -> None:
        self._closing = True

    async def _hand_over(self, commit: SessionCommit) -> None:
        deadline = asyncio.timeout(self.timeout_seconds)
        self._delivering = asyncio.current_task()
        try:
            async with deadline:
                await self.handler(commit)
        except Exception as error:
            if isinstance(error, TimeoutError) and deadline.expired():
                timeout = CommitTimeout(
                    f"The session store did not return within {self.timeout_seconds} seconds"
                )
                self._failure = timeout
                raise timeout from error
            self._failure = error
            raise
        finally:
            self._delivering = None
