from collections.abc import Iterable
from dataclasses import dataclass, field

from harnessed.errors import SessionFormatError
from harnessed.events import (
    AssistantMessageEvent,
    ModelRequestedEvent,
    ModelUsageRecordedEvent,
    OutputValidatedEvent,
    OutputValidationFailedEvent,
    RecordedEvent,
    StepEndedEvent,
    StepOutcome,
    StepStartedEvent,
    ToolCallFinishedEvent,
    TurnEndedEvent,
    TurnOutcome,
    TurnStartedEvent,
    UserMessageEvent,
)
from harnessed.models import AssistantMessage, ModelRequest, ModelUsage, StopReason
from harnessed.models.model import sum_usage
from harnessed.sessions.checkpoint import RequestCheckpoint, StepCheckpoint
from harnessed.sessions.records import AcceptedOutput, RejectedOutput
from harnessed.sessions.reopening import CompletedTool, RestoredTurn


def recorded_usage(events: Iterable[RecordedEvent]) -> ModelUsage:
    """Sum all model usage records in the supplied events, including compaction."""
    return sum_usage(event.usage for event in events if isinstance(event, ModelUsageRecordedEvent))


@dataclass(frozen=True)
class Step:
    __hash__ = None
    turn_id: str
    number: int
    events: tuple[RecordedEvent, ...]
    reason: StepOutcome | None = None
    _saved: StepCheckpoint | None = field(default=None, kw_only=True, repr=False)
    response: AssistantMessage | None = field(default=None, kw_only=True)
    stop_reason: StopReason | None = field(default=None, kw_only=True)
    answered: bool = field(default=False, kw_only=True)

    def __post_init__(self) -> None:
        object.__setattr__(self, "events", tuple(self.events))
        self._read_events()

    @property
    def attempt(self) -> RequestCheckpoint | None:
        if self._saved is not None:
            return self._saved.request
        return next(
            (RequestCheckpoint.of(e) for e in self.events if isinstance(e, ModelRequestedEvent)),
            None,
        )

    @property
    def accepted(self) -> tuple[AcceptedOutput, ...]:
        previous = self._saved.accepted if self._saved is not None else ()
        return (
            *previous,
            *(AcceptedOutput.of(e) for e in self.events if isinstance(e, OutputValidatedEvent)),
        )

    @property
    def rejected(self) -> tuple[RejectedOutput, ...]:
        previous = self._saved.rejected if self._saved is not None else ()
        return (
            *previous,
            *(
                RejectedOutput.of(e)
                for e in self.events
                if isinstance(e, OutputValidationFailedEvent)
            ),
        )

    @property
    def request(self) -> ModelRequest | None:
        return next(
            (event.request for event in self.events if isinstance(event, ModelRequestedEvent)),
            None,
        )

    @property
    def closed(self) -> bool:
        return self.reason is not None

    @property
    def unanswered(self) -> bool:
        """Whether an interruption closed this step before the model answered."""
        return self.reason is StepOutcome.INTERRUPTED and not self.answered

    def _read_events(self) -> None:
        if sum(isinstance(e, ModelRequestedEvent) for e in self.events) > 1:
            raise ValueError("A step contains at most one model request")
        if self._saved is not None and self._saved.reply is not None:
            object.__setattr__(self, "answered", not self._saved.reply.interrupted)
            object.__setattr__(self, "stop_reason", self._saved.reply.stop_reason)
            return
        for event in reversed(self.events):
            if isinstance(event, AssistantMessageEvent):
                object.__setattr__(self, "response", event.message)
                object.__setattr__(self, "stop_reason", event.stop_reason)
                object.__setattr__(self, "answered", not event.interrupted)
                return


@dataclass(frozen=True)
class Turn:
    __hash__ = None
    id: str
    events: tuple[RecordedEvent, ...]
    steps: tuple[Step, ...]
    reason: TurnOutcome | None = None
    _restored: RestoredTurn | None = field(default=None, kw_only=True, repr=False)
    _start: TurnStartedEvent | None = field(default=None, kw_only=True, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "events", tuple(self.events))
        object.__setattr__(self, "steps", tuple(self.steps))

    @property
    def closed(self) -> bool:
        return self.reason is not None

    @property
    def start(self) -> TurnStartedEvent:
        """The start metadata in the form returned by ActiveTurn.start()."""
        if self._start is not None:
            return self._start
        event = self.events[0]
        if not isinstance(event, TurnStartedEvent):
            raise SessionFormatError("A turn must begin with TurnStartedEvent")
        return event

    @property
    def latest_user_text(self) -> str:
        for event in reversed(self.events):
            if isinstance(event, UserMessageEvent):
                return event.message.text
        return self._restored.latest_user_text if self._restored is not None else ""

    @property
    def usage(self) -> ModelUsage:
        prior = self._restored.checkpoint.usage if self._restored is not None else None
        live = (e.usage for e in self.events if isinstance(e, ModelUsageRecordedEvent))
        return sum_usage(live if prior is None else (prior, *live))

    @property
    def output_failures(self) -> int:
        for event in reversed(self.events):
            if isinstance(event, OutputValidationFailedEvent):
                return event.attempt
        return self._restored.checkpoint.output_failures if self._restored is not None else 0

    @property
    def completed_tools(self) -> tuple[CompletedTool, ...]:
        """Calls and final statuses, including those completed before reopening."""
        previous = self._restored.completed_tools if self._restored is not None else ()
        live = (
            CompletedTool(e.call, e.result.status)
            for e in self.events
            if isinstance(e, ToolCallFinishedEvent)
        )
        return (*previous, *live)


class TurnProjection:
    """Incremental builder; immutable snapshots never reference its mutable buffers."""

    def __init__(self, events: Iterable[RecordedEvent] = ()) -> None:
        self._restored: RestoredTurn | None = None
        self._start: TurnStartedEvent | None = None
        self._closed: list[Turn] = []
        self._turn: str | None = None
        self._events: list[RecordedEvent] = []
        self._steps: list[Step] = []
        self._step: list[RecordedEvent] | None = None
        self._requests = 0
        self._open_snapshot: Turn | None = None
        self._snapshot: tuple[Turn, ...] | None = None
        for event in events:
            self.validate(event)
            self.apply(event)

    def restore(self, saved: RestoredTurn, start: TurnStartedEvent) -> None:
        """Seed snapshots and validation counters without admitting historical events.

        ``start`` is the turn's start with the output schema registered now.
        """
        self._restored = saved
        self._start = start
        turn = saved.checkpoint
        self._turn = turn.start.turn_id
        for number, earlier in enumerate(turn.earlier, start=1):
            self._steps.append(
                Step(
                    self._turn,
                    number,
                    (),
                    earlier.outcome,
                    answered=earlier.answered,
                    response=saved.answers[number - 1],
                )
            )
        latest = turn.latest
        if latest is not None:
            self._requests = int(latest.request is not None)
            self._step = []
            if latest.outcome is not None:
                self._steps.append(self._current_step(latest.outcome))
                self._step = None

    def release_closed(self) -> None:
        self._closed.clear()
        self._snapshot = None

    @property
    def closed_count(self) -> int:
        return len(self._closed)

    def validate(self, event: RecordedEvent) -> None:
        if isinstance(event, OutputValidatedEvent | OutputValidationFailedEvent):
            self._validate_output_verdict(event)
        match event:
            case StepStartedEvent() | StepEndedEvent():
                self._validate_step(event)
            case TurnStartedEvent():
                if self._turn is not None:
                    raise ValueError("A turn cannot start inside an open turn")
            case TurnEndedEvent():
                if self._turn is None or event.turn_id != self._turn or self._step is not None:
                    raise ValueError(
                        "TurnEndedEvent must close the current turn after its last step"
                    )
            case ModelRequestedEvent() if self._step is not None and self._requests:
                raise ValueError("A completed step must contain exactly one model request")

    def _validate_step(self, event: StepStartedEvent | StepEndedEvent) -> None:
        if isinstance(event, StepStartedEvent):
            if self._turn is None or event.turn_id != self._turn or self._step is not None:
                raise ValueError("A step must start inside its turn, after the previous step")
            if type(event.step) is not int or event.step != len(self._steps) + 1:
                raise ValueError("Steps must be numbered consecutively from one within each turn")
        elif isinstance(event, StepEndedEvent):
            if self._step is None or (event.turn_id, event.step) != (
                self._turn,
                len(self._steps) + 1,
            ):
                raise ValueError("StepEndedEvent must close the current step")
            if (
                event.reason in (StepOutcome.COMPLETED, StepOutcome.CONTEXT_LIMIT)
                and self._requests != 1
            ):
                raise ValueError("A completed step must contain exactly one model request")

    def _validate_output_verdict(
        self, event: OutputValidatedEvent | OutputValidationFailedEvent
    ) -> None:
        turn = self.open_turn
        start = turn.start if turn is not None else None
        answer = turn.steps[-1].response if turn is not None and self._step is not None else None
        if (
            start is None
            or start.output_schema is None
            or event.turn_id != self._turn
            or event.schema_id != start.output_schema.id
            or answer is None
            or event.message_id != answer.id
            or (
                event.call_id is not None
                and not any(call.id == event.call_id for call in answer.tool_calls)
            )
        ):
            raise ValueError("An output verdict must match the current structured answer")

    def apply(self, event: RecordedEvent) -> None:
        if isinstance(event, TurnStartedEvent):
            self._turn = event.turn_id
            self._events = []
            self._steps = []
        if self._turn is None:
            return
        self._snapshot = None
        self._open_snapshot = None
        self._events.append(event)
        if isinstance(event, StepStartedEvent):
            self._step = []
            self._requests = 0
        if self._step is not None:
            self._step.append(event)
            if isinstance(event, ModelRequestedEvent):
                self._requests += 1
        if isinstance(event, StepEndedEvent):
            self._steps.append(self._current_step(event.reason))
            self._step = None
        if isinstance(event, TurnEndedEvent):
            self._closed.append(
                Turn(
                    self._turn,
                    tuple(self._events),
                    tuple(self._steps),
                    event.reason,
                    _restored=self._restored,
                    _start=self._start,
                )
            )
            self._turn = None
            self._restored = None
            self._start = None
            self._events = []
            self._steps = []

    @property
    def open_turn(self) -> Turn | None:
        if self._turn is None:
            return None
        if self._open_snapshot is None:
            steps = tuple(self._steps)
            if self._step is not None:
                steps = (*steps, self._current_step())
            self._open_snapshot = Turn(
                self._turn,
                tuple(self._events),
                steps,
                _restored=self._restored,
                _start=self._start,
            )
        return self._open_snapshot

    @property
    def snapshot(self) -> tuple[Turn, ...]:
        if self._snapshot is None:
            current = self.open_turn
            self._snapshot = (
                (*self._closed, current) if current is not None else tuple(self._closed)
            )
        return self._snapshot

    def _current_step(self, reason: StepOutcome | None = None) -> Step:
        assert self._turn is not None and self._step is not None
        number = len(self._steps) + 1
        saved = self._restored
        if (
            saved is not None
            and saved.checkpoint.latest is not None
            and number == saved.checkpoint.latest.number
        ):
            return Step(
                self._turn,
                number,
                tuple(self._step),
                reason,
                _saved=saved.checkpoint.latest,
                response=saved.answers[-1],
            )
        return Step(self._turn, number, tuple(self._step), reason)
