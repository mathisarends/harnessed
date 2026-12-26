import json
from dataclasses import dataclass, field
from functools import cache
from typing import Annotated, Any, Literal, Protocol, runtime_checkable

from pydantic import PlainSerializer, PlainValidator, TypeAdapter, ValidationInfo, WithJsonSchema

from harnessed.errors import OutputUnavailable, RecordError
from harnessed.events import (
    AssistantMessageEvent,
    CompactionAppliedEvent,
    EventKind,
    OutputValidatedEvent,
    OutputValidationFailedEvent,
    RecordedEvent,
    StepToolsSelectedEvent,
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
    TurnEndedEvent,
    TurnOutcome,
    TurnStartedEvent,
)
from harnessed.events.unions import SESSION_EVENT_TYPES
from harnessed.models import (
    Message,
    ModelUsage,
    OutputSchema,
    StopReason,
    ToolCall,
    ToolResult,
    to_dict,
)
from harnessed.sessions import SessionState
from harnessed.sessions.history import derive_messages
from harnessed.sessions.projections.turns import recorded_usage

from .contracts import OutputTypes, OutputValues


@dataclass(frozen=True, slots=True)
class _NoOutput:
    type: Literal[EventKind.OUTPUT_UNAVAILABLE] = EventKind.OUTPUT_UNAVAILABLE


_NO_OUTPUT = _NoOutput()


@runtime_checkable
class EventCatalog(Protocol):
    """Finds the class of an event tag, as a session's ``EventRegistry`` does."""

    def kind(self, tag: str) -> type | None:
        """Return the event class registered for ``tag``, if any."""
        ...


@cache
def _event_adapter(kind: type[RecordedEvent]) -> TypeAdapter[RecordedEvent]:
    return TypeAdapter(kind)


def _result_event(value: object, info: ValidationInfo) -> RecordedEvent:
    if isinstance(value, RecordedEvent):
        return value
    tag = value.get("type") if isinstance(value, dict) else None
    if not isinstance(tag, str):
        raise RecordError("Result events require tagged data")
    catalog = info.context.get("events") if isinstance(info.context, dict) else None
    kind = catalog.kind(tag) if isinstance(catalog, EventCatalog) else SESSION_EVENT_TYPES.get(tag)
    if kind is None or not issubclass(kind, RecordedEvent):
        raise RecordError(f"Unknown result event type: {tag}")
    payload = json.dumps(value, allow_nan=False)
    return _event_adapter(kind).validate_json(payload, strict=True)


type ResultEvent = Annotated[
    RecordedEvent,
    StepToolsSelectedEvent,
    PlainValidator(_result_event),
    PlainSerializer(to_dict, when_used="json"),
    WithJsonSchema(
        {"type": "object", "required": ["type"], "properties": {"type": {"type": "string"}}}
    ),
]


@dataclass(frozen=True, slots=True)
class RunResult[T]:
    __hash__ = None
    text: str
    events: tuple[ResultEvent, ...]
    usage: Annotated[ModelUsage, PlainSerializer(to_dict, when_used="json")] = field(
        default_factory=lambda: ModelUsage(0)
    )
    stop_reason: StopReason | None = None
    outcome: TurnOutcome = field(default=TurnOutcome.COMPLETED, kw_only=True)
    turn_id: str | None = None
    messages: tuple[Message, ...] = ()
    state: SessionState = field(default_factory=SessionState, kw_only=True)
    _output: T | _NoOutput = field(default=_NO_OUTPUT, repr=False, kw_only=True)

    @property
    def completed(self) -> bool:
        return self.outcome is TurnOutcome.COMPLETED and self.stop_reason in (None, StopReason.END)

    @property
    def output(self) -> T:
        if isinstance(self._output, _NoOutput):
            raise OutputUnavailable("This turn ended without a validated structured answer")
        return self._output

    def require_output(self) -> T:
        if not self.completed or isinstance(self._output, _NoOutput):
            reason = self.outcome
            if reason is TurnOutcome.COMPLETED and self.stop_reason is not None:
                raise OutputUnavailable(f"Model stopped with {self.stop_reason.value}")
            raise OutputUnavailable(
                f"Turn ended with {reason.value}; a completed output is unavailable"
            )
        return self._output

    @property
    def tool_calls(self) -> tuple[tuple[ToolCall, ToolResult], ...]:
        control_calls = {
            e.call_id
            for e in self.events
            if isinstance(e, OutputValidatedEvent | OutputValidationFailedEvent)
        }
        requested = [
            event.call
            for event in self.events
            if isinstance(event, ToolCallRequestedEvent) and event.parent_call_id is None
        ]
        calls = {call.id: call for call in requested if call.id not in control_calls}
        finished = (
            event
            for event in self.events
            if isinstance(event, ToolCallFinishedEvent) and event.parent_call_id is None
        )
        return tuple((calls[e.call_id], e.result) for e in finished if e.call_id in calls)


def _result_from_events(
    events: tuple[RecordedEvent, ...], *, output: object = None, state: SessionState | None = None
) -> RunResult[Any]:
    final = _last_answer(events)
    turn = next((e for e in events if isinstance(e, TurnEndedEvent)), None)
    outcome = turn.reason if turn is not None else TurnOutcome.DISCARDED
    reason = final.stop_reason if final is not None else None
    if (
        reason is StopReason.TOOL_CALLS
        and final is not None
        and any(
            isinstance(e, OutputValidatedEvent) and e.message_id == final.message.id for e in events
        )
    ):
        reason = StopReason.END
    return RunResult(
        final.message.answer_text if final else "",
        events,
        turn.usage if turn is not None else recorded_usage(events),
        reason,
        turn.turn_id if turn else None,
        derive_messages(
            tuple(event for event in events if not isinstance(event, CompactionAppliedEvent))
        ),
        outcome=outcome,
        state=state if state is not None else SessionState(),
        _output=output,
    )


def _last_answer(
    events: tuple[RecordedEvent, ...],
) -> AssistantMessageEvent | StepToolsSelectedEvent | None:
    for event in reversed(events):
        if isinstance(event, AssistantMessageEvent | StepToolsSelectedEvent):
            return event
    return None


class RunResultBuilder:
    def __init__(self, outputs: OutputTypes, values: OutputValues) -> None:
        self.outputs = outputs
        self.values = values

    def __call__(
        self,
        events: tuple[RecordedEvent, ...],
        *,
        schema: OutputSchema | None = None,
        state: SessionState | None = None,
    ) -> RunResult[Any]:
        start = next((e for e in events if isinstance(e, TurnStartedEvent)), None)
        schema = start.output_schema if start is not None else schema
        value = _NO_OUTPUT if schema is not None else None
        final = _last_answer(events)
        proof: OutputValidatedEvent | None = None
        if final is not None:
            answer = final.message.id
            proof = next(
                (
                    e
                    for e in reversed(events)
                    if isinstance(e, OutputValidatedEvent) and e.message_id == answer
                ),
                None,
            )
        if proof is not None and schema is not None:
            if proof.id in self.values:
                value = self.values.pop(proof.id)
            else:
                value, _ = self.outputs.resolve(schema.id).parse(dict(proof.data))
        return _result_from_events(events, output=value, state=state)
