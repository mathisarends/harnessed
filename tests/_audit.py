import json
from collections.abc import Iterable
from functools import cache
from typing import Any

from pydantic import TypeAdapter

from harnessed import Session
from harnessed.events import Model, RecordedEvent
from harnessed.events import Session as SessionEvents
from harnessed.events import Step as StepEvents
from harnessed.events import Turn as TurnEvents
from harnessed.events.registry import EventRegistry
from harnessed.models import ModelRequest, ModelUsage
from harnessed.models.model import sum_usage
from harnessed.models.values import to_dict
from harnessed.sessions.history import derive_messages, derive_requests
from harnessed.sessions.hooks import SessionAppended
from harnessed.sessions.projections.approvals import ApprovalState
from harnessed.sessions.projections.control import RunControl
from harnessed.sessions.projections.inbox import Inbox
from harnessed.sessions.projections.turns import Step, Turn


class Audit:
    """Test-owned capture; the runtime deliberately does not archive old turns."""

    def __init__(self, session: Session) -> None:
        self._events: list[RecordedEvent] = list(session.events)
        session.scope.on(SessionAppended, self._record)

    def _record(self, event: SessionAppended) -> None:
        self._events.append(event.event)

    @property
    def events(self) -> tuple[RecordedEvent, ...]:
        return tuple(self._events)

    @property
    def turns(self) -> tuple[Turn, ...]:
        return derive_turns(self.events)

    @property
    def requests(self) -> tuple[ModelRequest, ...]:
        return derive_requests(self.events)


class AuditProjection:
    """Read exported audit records without creating or restoring a runtime."""

    def __init__(self, events: Iterable[RecordedEvent]) -> None:
        self.events = tuple(events)
        registry = EventRegistry({type(event) for event in self.events})
        for event in self.events:
            registry.validate(event)
        self.approvals = ApprovalState(self.events)
        self.turns = derive_turns(self.events)
        self.inbox = Inbox(self.events)
        self.control = derive_control(self.events)
        self.messages = derive_messages(self.events)
        self.requests = derive_requests(self.events)
        self.usage: ModelUsage = sum_usage(
            event.usage for event in self.events if isinstance(event, Model.UsageRecordedEvent)
        )


def derive_control(events: Iterable[RecordedEvent]) -> RunControl:
    control = RunControl()
    for event in events:
        if isinstance(event, SessionEvents.ControlChangedEvent):
            control = RunControl(event.state, event.keep_inbox)
    return control


def derive_turns(events: Iterable[RecordedEvent]) -> tuple[Turn, ...]:
    events = tuple(events)
    turns, steps = [], []
    turn_start = step_start = None
    turn_id = None
    step_number = 0
    for seq, event in enumerate(events):
        if isinstance(event, TurnEvents.StartedEvent):
            if turn_start is not None:
                raise ValueError("A turn cannot start inside an open turn")
            turn_start, turn_id, steps = seq, event.turn_id, []
        elif isinstance(event, StepEvents.StartedEvent):
            if turn_start is None or event.turn_id != turn_id or step_start is not None:
                raise ValueError("A step must start inside its turn, after the previous step")
            if type(event.step) is not int or event.step != len(steps) + 1:
                raise ValueError("Steps must be numbered consecutively from one within each turn")
            step_start, step_number = seq, event.step
        elif isinstance(event, StepEvents.EndedEvent):
            if step_start is None or (event.turn_id, event.step) != (turn_id, step_number):
                raise ValueError("Step.EndedEvent must close the current step")
            assert turn_id is not None
            steps.append(Step(turn_id, step_number, events[step_start : seq + 1], event.reason))
            step_start = None
        elif isinstance(event, TurnEvents.EndedEvent):
            if turn_start is None or event.turn_id != turn_id or step_start is not None:
                raise ValueError("Turn.EndedEvent must close the current turn after its last step")
            assert turn_id is not None
            turns.append(Turn(turn_id, events[turn_start : seq + 1], tuple(steps), event.reason))
            turn_start, turn_id = None, None
    if turn_start is not None:
        assert turn_id is not None
        if step_start is not None:
            steps.append(Step(turn_id, step_number, events[step_start:]))
        turns.append(Turn(turn_id, events[turn_start:], tuple(steps)))
    return tuple(turns)


@cache
def _adapter(kind: type) -> TypeAdapter[Any]:
    return TypeAdapter(kind)


def roundtrip[E: RecordedEvent](event: E) -> E:
    """Return ``event`` as an application reads it back after storing it as JSON."""
    payload = json.dumps(to_dict(event), allow_nan=False)
    return _adapter(type(event)).validate_json(payload, strict=True)
