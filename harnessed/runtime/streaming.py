from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any

from harnessed.errors import SessionClosed
from harnessed.events import (
    ApprovalNeededEvent,
    CompactionAppliedEvent,
    CompactionFinishedEvent,
    CompactionStartedEvent,
    ControlState,
    InboxAddedEvent,
    InboxRemovedEvent,
    ModelAttemptFinishedEvent,
    ModelAttemptStartedEvent,
    ModelRequestedEvent,
    ModelRequestFailedEvent,
    ModelRetryScheduledEvent,
    OutputValidatedEvent,
    OutputValidationFailedEvent,
    ReasoningDeltaEvent,
    RecordedEvent,
    SessionControlChangedEvent,
    SessionStatusChangedEvent,
    SpillCreatedEvent,
    SpillExpiredEvent,
    SubagentApprovalRequestedEvent,
    SubagentFinishedEvent,
    SubagentLinkedEvent,
    SubagentMessageSentEvent,
    SubagentStartedEvent,
    SubagentUpdatedEvent,
    TextDeltaEvent,
    ToolArgumentsDeltaEvent,
    ToolCallFinishedEvent,
    ToolCallGenerationStartedEvent,
    ToolCallRequestedEvent,
    ToolExecutionStartedEvent,
    ToolProgressEvent,
    TransientEvent,
    TurnEndedEvent,
    TurnStartedEvent,
)
from harnessed.events.deltas import coalesce_deltas
from harnessed.events.live import LIVE_EVENT_TYPES
from harnessed.events.stream import StreamItem, TurnResultEvent
from harnessed.events.unions import SESSION_EVENT_TYPES
from harnessed.output.result import RunResult
from harnessed.sessions.buffering import EventBuffer
from harnessed.sessions.control import SessionControl, SessionStatus
from harnessed.sessions.inbox import SessionInbox


class StreamProjection:
    def __init__(self) -> None:
        self._calls: set[str] = set()
        self._control_calls: set[str] = set()
        self._status: SessionStatus | None = None

    def project(self, event: RecordedEvent | TransientEvent) -> StreamItem[Any] | None:
        shown: StreamItem[Any] | None = None
        match event:
            case (
                OutputValidatedEvent(call_id=call_id) | OutputValidationFailedEvent(call_id=call_id)
            ):
                if call_id is not None:
                    self._control_calls.add(call_id)
            case ToolCallRequestedEvent(call=call) if call.id not in self._control_calls:
                self._calls.add(call.id)
                shown = event
            case (
                ToolExecutionStartedEvent(call_id=call_id) | ToolProgressEvent(call_id=call_id)
            ) if call_id in self._calls:
                shown = event
            case ToolCallFinishedEvent(call_id=call_id) if call_id in self._calls:
                self._calls.discard(call_id)
                shown = event
            case TurnStartedEvent() | SessionControlChangedEvent():
                status = _stream_status(event)
                if status != self._status:
                    self._status = status
                    shown = SessionStatusChangedEvent(status)
            case _ if _always_shown(event):
                shown = event
        return shown


async def project_stream_events(
    raw: AsyncGenerator[RecordedEvent | TransientEvent, None],
    *,
    completion: Callable[[], Awaitable[RunResult[Any]]],
) -> AsyncGenerator[StreamItem[Any], None]:
    projection = StreamProjection()
    try:
        async for event in raw:
            item = projection.project(event)
            if item is not None:
                yield item
        result = await completion()
        yield TurnResultEvent(result)
    finally:
        await raw.aclose()


class TurnStreams:
    def __init__(self, control: SessionControl, inbox: SessionInbox) -> None:
        self._control = control
        self._inbox = inbox
        self._queues: set[EventBuffer[RecordedEvent | TransientEvent | None]] = set()

    def __len__(self) -> int:
        return len(self._queues)

    def attach(self, buffer_size: int) -> EventBuffer[RecordedEvent | TransientEvent | None]:
        queue: EventBuffer[RecordedEvent | TransientEvent | None] = EventBuffer(
            buffer_size, merge=coalesce_deltas
        )
        self._queues.add(queue)
        return queue

    def detach(self, queue: EventBuffer[RecordedEvent | TransientEvent | None]) -> None:
        self._queues.discard(queue)

    def publish(self, event: RecordedEvent | TransientEvent | None) -> None:
        for queue in tuple(self._queues):
            if not queue.put(event):
                self._queues.discard(queue)

    async def follow(
        self, queue: EventBuffer[RecordedEvent | TransientEvent | None], input_id: str
    ) -> AsyncGenerator[RecordedEvent | TransientEvent, None]:
        try:
            turn_id = None
            while True:
                event = await queue.get()
                if event is None:
                    if self._control.error is not None:
                        raise self._control.error
                    if self._control.closing or self._control.status is SessionStatus.CLOSED:
                        raise SessionClosed(
                            "This handle closed before the turn finished; "
                            "use an earlier conversation snapshot to continue"
                        )
                    if any(item.id == input_id for item in self._inbox.pending):
                        self._control.wake()
                        continue
                    return
                if isinstance(event, TurnStartedEvent) and event.input_id == input_id:
                    turn_id = event.turn_id
                if turn_id is None:
                    if isinstance(event, InboxAddedEvent) and event.message.id == input_id:
                        yield event
                    if isinstance(event, InboxRemovedEvent) and event.message_id == input_id:
                        yield event
                        return
                    continue
                yield event
                if isinstance(event, TurnEndedEvent) and event.turn_id == turn_id:
                    if self._control.error is not None:
                        raise self._control.error
                    return
        finally:
            self._queues.discard(queue)


def _stream_status(event: TurnStartedEvent | SessionControlChangedEvent) -> SessionStatus:
    match event:
        case SessionControlChangedEvent(state=ControlState.PAUSED):
            return SessionStatus.PAUSED
        case SessionControlChangedEvent(
            state=ControlState.STOPPING | ControlState.ABORTING | ControlState.STOPPED
        ):
            return SessionStatus.STOPPING
        case _:
            return SessionStatus.RUNNING


def _always_shown(event: RecordedEvent | TransientEvent) -> bool:
    match event:
        case (
            TextDeltaEvent()
            | ReasoningDeltaEvent()
            | ApprovalNeededEvent()
            | ToolCallGenerationStartedEvent()
            | ToolArgumentsDeltaEvent()
            | CompactionStartedEvent()
            | CompactionFinishedEvent()
            | ModelAttemptStartedEvent()
            | ModelAttemptFinishedEvent()
            | ModelRetryScheduledEvent()
            | ModelRequestedEvent()
            | ModelRequestFailedEvent()
            | CompactionAppliedEvent()
            | SpillCreatedEvent()
            | SpillExpiredEvent()
            | SubagentLinkedEvent()
            | SubagentStartedEvent()
            | SubagentFinishedEvent()
            | SubagentApprovalRequestedEvent()
            | SubagentUpdatedEvent()
            | SubagentMessageSentEvent()
        ):
            return True
        case _:
            return event.type not in SESSION_EVENT_TYPES and event.type not in LIVE_EVENT_TYPES
