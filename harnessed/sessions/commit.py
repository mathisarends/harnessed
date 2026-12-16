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


@dataclass(frozen=True)
class SessionCommit:
    """What a store writes in one transaction to keep a session reopenable.

    Append ``messages``, keyed by ``(session_id, position)``, and replace the
    stored checkpoint with ``checkpoint``. Together they are everything needed
    to reopen the session.

    ``events`` are the recorded events since the previous commit, in order. They
    let an application update its own rows or audit log in the same
    transaction. Harnessed never reads them back.
    """

    __hash__ = None

    session_id: str
    messages: tuple[StoredMessage, ...]
    checkpoint: SessionCheckpoint
    events: tuple[RecordedEvent, ...] = ()


type CommitHandler = Callable[[SessionCommit], Awaitable[None]]
"""An application callback that stores one commit before returning."""


class CommitCapture(NamedTuple):
    """The messages a session has not stored yet and its current checkpoint."""

    messages: tuple[StoredMessage, ...]
    checkpoint: SessionCheckpoint


class CommitDelivery:
    """Deliver a session's changes to an application handler at barriers.

    Input admission, model request and tool execution intent, tool results,
    turn completion, controls, approvals, plugin values, compaction and custom
    recorded events are barriers: their append returns only after the handler
    returned. Other changes ride along with the next barrier or explicit flush.
    A failing handler raises to the appending caller and rejects every later
    admission with the same error: the application's last stored commit stays
    the truth, and the conversation continues by reopening from it.

    The handler runs while the log holds its admission lock, so it must not
    write to or flush its own log. ``timeout_seconds`` bounds each delivery;
    an expired delivery fails like a raising handler, with ``CommitTimeout``.
    """

    def __init__(self, handler: CommitHandler, *, timeout_seconds: float | None = None) -> None:
        self.handler = handler
        self.timeout_seconds = timeout_seconds
        self._pending: list[RecordedEvent] = []
        self._closing = False
        self._failure: BaseException | None = None
        self._delivering: asyncio.Task[object] | None = None

    @property
    def failed(self) -> bool:
        """Whether a delivery raised; later admissions are rejected."""
        return self._failure is not None

    def check(self) -> None:
        """Reject admission after a failed delivery."""
        if self._failure is not None:
            raise self._failure

    def check_reentry(self) -> None:
        """Reject a write or flush from the task that is running the store's write.

        Tasks the handler spawns cannot be detected; they wait for the lock.
        """
        task = asyncio.current_task()
        if task is not None and task is self._delivering:
            raise SessionStateError("A session store cannot write to or flush its own session")

    def record(self, event: RecordedEvent) -> bool:
        """Queue an event and report whether it must be delivered before admission returns."""
        self._pending.append(event)
        # Kernel-owned teardown can still remove named facts after the runtime closes.
        return (
            self._closing or isinstance(event, _BARRIERS) or event.type not in SESSION_EVENT_TYPES
        )

    async def deliver(self, capture: Callable[[], CommitCapture]) -> bool:
        """Hand pending changes to the application while the owning log holds its lock.

        Return whether there was anything to write.
        """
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
        """Deliver every later change immediately."""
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
