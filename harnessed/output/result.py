import json
from dataclasses import dataclass, field
from functools import cache
from typing import Annotated, Any, Literal, Protocol, runtime_checkable

from pydantic import PlainSerializer, PlainValidator, TypeAdapter, ValidationInfo, WithJsonSchema

from harnessed.errors import OutputUnavailable
from harnessed.events import (
    AssistantMessageEvent,
    CompactionAppliedEvent,
    EventKind,
    OutputValidatedEvent,
    OutputValidationFailedEvent,
    RecordedEvent,
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
    TurnEndedEvent,
    TurnOutcome,
    TurnStartedEvent,
)
from harnessed.events.unions import SESSION_EVENT_TYPES
from harnessed.models import Message, ModelUsage, OutputSchema, StopReason, ToolCall, ToolResult
from harnessed.models.values import to_dict
from harnessed.sessions import SessionState
from harnessed.sessions.history import derive_messages
from harnessed.sessions.projections.turns import recorded_usage

from .contracts import OutputTypes, OutputValues


@dataclass(frozen=True)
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


def _result_event(value: Any, info: ValidationInfo) -> RecordedEvent:
    """Read a result event back; application events need their catalog as context."""
    if isinstance(value, RecordedEvent):
        return value
    tag = value.get("type") if isinstance(value, dict) else None
    if not isinstance(tag, str):
        raise ValueError("Result events require tagged data")
    catalog = info.context.get("events") if isinstance(info.context, dict) else None
    kind = catalog.kind(tag) if isinstance(catalog, EventCatalog) else SESSION_EVENT_TYPES.get(tag)
    if kind is None or not issubclass(kind, RecordedEvent):
        raise ValueError(f"Unknown result event type: {tag}")
    payload = json.dumps(value, allow_nan=False)
    return _event_adapter(kind).validate_json(payload, strict=True)


type ResultEvent = Annotated[
    RecordedEvent,
    PlainValidator(_result_event),
    PlainSerializer(to_dict, when_used="json"),
    WithJsonSchema(
        {"type": "object", "required": ["type"], "properties": {"type": {"type": "string"}}}
    ),
]


@dataclass(frozen=True)
class RunResult[T]:
    """The final answer and effects of one turn, including its typed output."""

    __hash__ = None
    text: str
    events: tuple[ResultEvent, ...]
    usage: Annotated[ModelUsage, PlainSerializer(to_dict, when_used="json")] = field(
        default_factory=lambda: ModelUsage(0)
    )
    stop_reason: StopReason = StopReason.END
    turn_id: str | None = None
    messages: tuple[Message, ...] = ()
    state: SessionState = field(default_factory=SessionState, kw_only=True)
    _output: T | _NoOutput = field(default=_NO_OUTPUT, repr=False, kw_only=True)

    @property
    def completed(self) -> bool:
        """Whether the turn ended with a final answer rather than a limit, stop or discard."""
        return self.stop_reason is StopReason.END

    @property
    def output(self) -> T:
        """Return the validated value; interrupted structured turns may have none."""
        if isinstance(self._output, _NoOutput):
            raise OutputUnavailable("This turn ended without a validated structured answer")
        return self._output

    def require_output(self) -> T:
        """Return the output only after successful completion, or explain its absence.

        Unstructured completed runs return None. Use text and stop_reason to
        inspect partial answers without asserting successful completion.
        """
        if not self.completed or isinstance(self._output, _NoOutput):
            raise OutputUnavailable(
                f"Turn ended with {self.stop_reason.value}; a completed output is unavailable"
            )
        return self._output

    @property
    def tool_calls(self) -> tuple[tuple[ToolCall, ToolResult], ...]:
        control_calls = {
            e.call_id
            for e in self.events
            if isinstance(e, OutputValidatedEvent | OutputValidationFailedEvent)
        }
        calls = {
            event.call.id: event.call
            for event in self.events
            if isinstance(event, ToolCallRequestedEvent) and event.call.id not in control_calls
        }
        return tuple(
            (calls[event.call_id], event.result)
            for event in self.events
            if isinstance(event, ToolCallFinishedEvent) and event.call_id in calls
        )


def _result_from_events(
    events: tuple[RecordedEvent, ...], *, output: Any = None, state: SessionState | None = None
) -> RunResult[Any]:
    """Build a turn-scoped result, giving explicit termination precedence."""
    final = next((e for e in reversed(events) if isinstance(e, AssistantMessageEvent)), None)
    turn = next((e for e in events if isinstance(e, TurnEndedEvent)), None)
    if turn is None:
        reason = StopReason.DISCARDED
    elif turn.reason != TurnOutcome.COMPLETED:
        reason = (
            StopReason.ABORTED
            if turn.reason == TurnOutcome.INTERRUPTED
            else StopReason(turn.reason)
        )
    else:
        reason = final.stop_reason if final and final.stop_reason else StopReason.END
        if reason == StopReason.TOOL_CALLS and any(
            isinstance(e, OutputValidatedEvent)
            and final is not None
            and e.message_id == final.message.id
            for e in events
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
        state=state if state is not None else SessionState(),
        _output=output,
    )


class RunResults:
    """Materialize turn answers using the application's registered output contracts."""

    def __init__(self, outputs: OutputTypes, values: OutputValues) -> None:
        self.outputs = outputs
        self.values = values

    def build(
        self,
        events: tuple[RecordedEvent, ...],
        *,
        schema: OutputSchema | None = None,
        state: SessionState | None = None,
    ) -> RunResult[Any]:
        start = next((e for e in events if isinstance(e, TurnStartedEvent)), None)
        schema = start.output_schema if start is not None else schema
        value = _NO_OUTPUT if schema is not None else None
        final = next((e for e in reversed(events) if isinstance(e, AssistantMessageEvent)), None)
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
