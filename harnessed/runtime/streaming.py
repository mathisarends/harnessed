from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any

from harnessed.errors import SessionClosed
from harnessed.events import (
    Approval,
    Compaction,
    ControlState,
    Inbox,
    Model,
    Output,
    Reasoning,
    RecordedEvent,
    Session,
    Spill,
    Subagent,
    Text,
    Tool,
    TransientEvent,
    Turn,
)
from harnessed.events.deltas import coalesce_deltas
from harnessed.events.live import LIVE_EVENT_TYPES
from harnessed.events.stream import StreamItem, TurnResultEvent
from harnessed.events.unions import SESSION_EVENT_TYPES
from harnessed.output.result import RunResult
from harnessed.sessions.buffering import EventBuffer
from harnessed.sessions.control import SessionControl, SessionStatus
from harnessed.sessions.inbox import SessionInbox


async def project_stream_events(
    raw: AsyncGenerator[RecordedEvent | TransientEvent, None],
    *,
    completion: Callable[[], Awaitable[RunResult[Any]]],
) -> AsyncGenerator[StreamItem[Any], None]:
    """Project UI events, yielding one terminal result after normal exhaustion."""
    calls: set[str] = set()
    control_calls: set[str] = set()
    previous_status: SessionStatus | None = None
    try:
        async for event in raw:
            match event:
                case (
                    Output.ValidatedEvent(call_id=call_id)
                    | Output.ValidationFailedEvent(call_id=call_id)
                ):
                    if call_id is not None:
                        control_calls.add(call_id)
                case (
                    Text.DeltaEvent()
                    | Reasoning.DeltaEvent()
                    | Approval.NeededEvent()
                    | Tool.CallGenerationStartedEvent()
                    | Tool.ArgumentsDeltaEvent()
                    | Compaction.StartedEvent()
                    | Compaction.FinishedEvent()
                    | Model.AttemptStartedEvent()
                    | Model.AttemptFinishedEvent()
                    | Model.RetryScheduledEvent()
                    | Model.RequestedEvent()
                    | Model.RequestFailedEvent()
                    | Compaction.AppliedEvent()
                    | Spill.CreatedEvent()
                    | Spill.ExpiredEvent()
                ):
                    yield event
                case RecordedEvent() | TransientEvent() if (
                    event.type not in SESSION_EVENT_TYPES and event.type not in LIVE_EVENT_TYPES
                ):
                    yield event
                case (
                    Subagent.LinkedEvent()
                    | Subagent.StartedEvent()
                    | Subagent.FinishedEvent()
                    | Subagent.ApprovalRequestedEvent()
                    | Subagent.UpdatedEvent()
                    | Subagent.MessageSentEvent()
                ):
                    yield event
                case Tool.CallRequestedEvent(call=call) if call.id not in control_calls:
                    calls.add(call.id)
                    yield event
                case (
                    Tool.ExecutionStartedEvent(call_id=call_id)
                    | Tool.ProgressEvent(call_id=call_id)
                ) if call_id in calls:
                    yield event
                case Tool.CallFinishedEvent(call_id=call_id) if call_id in calls:
                    yield event
                    calls.discard(call_id)
                case Turn.StartedEvent() | Session.ControlChangedEvent():
                    # A subsequent turn may already be running when this consumer resumes.
                    status = _stream_status(event)
                    if status != previous_status:
                        previous_status = status
                        yield Session.StatusChangedEvent(status)
        result = await completion()
        yield TurnResultEvent(result)
    finally:
        await raw.aclose()


class TurnStreams:
    """Fan session events out to open stream() buffers and follow one run per buffer.

    A buffer that overflows is detached; the run continues without it.
    """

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
        """Deliver an event, or None when the driver stops, to every attached buffer."""
        for queue in tuple(self._queues):
            if not queue.put(event):
                self._queues.discard(queue)

    async def follow(
        self, queue: EventBuffer[RecordedEvent | TransientEvent | None], input_id: str
    ) -> AsyncGenerator[RecordedEvent | TransientEvent, None]:
        """Yield one run's records from its admission until its turn ends or is discarded."""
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
                if isinstance(event, Turn.StartedEvent) and event.input_id == input_id:
                    turn_id = event.turn_id
                if turn_id is None:
                    if isinstance(event, Inbox.AddedEvent) and event.message.id == input_id:
                        yield event
                    if isinstance(event, Inbox.RemovedEvent) and event.message_id == input_id:
                        yield event
                        return
                    continue
                yield event
                if isinstance(event, Turn.EndedEvent) and event.turn_id == turn_id:
                    if self._control.error is not None:
                        raise self._control.error
                    return
        finally:
            self._queues.discard(queue)


def _stream_status(event: Turn.StartedEvent | Session.ControlChangedEvent) -> SessionStatus:
    match event:
        case Session.ControlChangedEvent(state=ControlState.PAUSED):
            return SessionStatus.PAUSED
        case Session.ControlChangedEvent(
            state=ControlState.STOPPING | ControlState.ABORTING | ControlState.STOPPED
        ):
            return SessionStatus.STOPPING
        case _:
            return SessionStatus.RUNNING
