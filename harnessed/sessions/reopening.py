from collections.abc import Iterator, Sequence
from dataclasses import replace
from itertools import pairwise
from typing import NamedTuple

from harnessed.events import DurableEvent, Model, Observation, Step, StepOutcome, Tool
from harnessed.events import Message as MessageEvents
from harnessed.models import (
    AssistantMessage,
    Message,
    ModelRequest,
    OutputSchema,
    ToolCall,
    ToolMessage,
    ToolRequirement,
    ToolResult,
    UserMessage,
)

from .checkpoint import CallCheckpoint, StepCheckpoint, StoredMessage, TurnCheckpoint
from .state import HistoryEntry


class _Step(NamedTuple):
    """One step of the open turn; only the latest one carries its full checkpoint."""

    number: int
    start: int
    outcome: StepOutcome | None
    answered: bool
    latest: StepCheckpoint | None = None


class OpenTurn:
    """Rebuild the events of a stored open turn from its messages and checkpoint.

    The runtime reads a turn through its events. The rebuilt ones state what the
    checkpoint knows: they let the loop decide and the latest step finish, and
    they are not a copy of the events that were originally emitted.
    """

    def __init__(
        self,
        checkpoint: TurnCheckpoint,
        stored: Sequence[StoredMessage],
        context: Sequence[HistoryEntry],
    ) -> None:
        self._checkpoint = checkpoint
        self._start = checkpoint.start
        self._turn_id = checkpoint.start.turn_id
        self._messages = [entry for entry in stored if entry.turn_id == self._turn_id]
        self._context = context
        self._calls: dict[str, ToolCall] = {}

    def events(self) -> Iterator[DurableEvent]:
        yield self._start.event()
        if self._checkpoint.usage is not None:
            yield Model.UsageRecordedEvent(self._checkpoint.usage)
        steps = self._steps()
        first = steps[0].start if steps else None
        for entry in self._between(0, first):
            yield from self._recorded(entry, None)
        bounds = [*(step.start for step in steps), None]
        for step, (start, end) in zip(steps, pairwise(bounds), strict=True):
            assert start is not None
            yield from self._step(step, self._between(start, end))

    def _steps(self) -> list[_Step]:
        checkpoint = self._checkpoint
        steps = [
            _Step(number, step.start, step.outcome, step.answered)
            for number, step in enumerate(checkpoint.earlier, start=1)
        ]
        latest = checkpoint.latest
        if latest is not None:
            answered = latest.reply is not None and not latest.reply.interrupted
            steps.append(_Step(latest.number, latest.start, latest.outcome, answered, latest))
        return steps

    def _between(self, start: int, end: int | None) -> list[StoredMessage]:
        return [
            entry
            for entry in self._messages
            if entry.position >= start and (end is None or entry.position < end)
        ]

    def _step(self, step: _Step, entries: list[StoredMessage]) -> Iterator[DurableEvent]:
        yield Step.StartedEvent(self._turn_id, step.number)
        if step.latest is not None and step.latest.request is not None:
            yield self._request(step.latest, entries)
        for entry in entries:
            yield from self._recorded(entry, step)
        if step.outcome is not None:
            yield Step.EndedEvent(self._turn_id, step.number, step.outcome)

    def _request(self, step: StepCheckpoint, entries: list[StoredMessage]) -> Model.RequestedEvent:
        request = step.request
        assert request is not None
        answer = next(
            (entry.position for entry in entries if isinstance(entry.message, AssistantMessage)),
            None,
        )
        sent = tuple(
            entry.message
            for entry in self._context
            if answer is None or entry.position < answer or _is_summary(entry.message)
        )
        schema: OutputSchema | None = self._start.output_schema
        if request.output_mode is None:
            schema = None
        elif schema is not None:
            schema = replace(schema, mode=request.output_mode)
        return Model.RequestedEvent(
            ModelRequest(
                sent,
                settings=self._start.settings,
                output_schema=schema,
                tool_requirement=(
                    ToolRequirement.no_tool() if request.final else ToolRequirement()
                ),
            ),
            model=request.model,
            request_id=request.id,
            retry_group_id=request.retry_group_id,
            retry_kind=request.retry_kind,
            attempt=request.attempt,
            max_retries=request.max_retries,
        )

    def _recorded(self, entry: StoredMessage, step: _Step | None) -> Iterator[DurableEvent]:
        message = entry.message
        if isinstance(message, AssistantMessage) and step is not None:
            yield from self._answer(message, step)
        elif isinstance(message, ToolMessage) and message.tool_call_id in self._calls:
            yield Tool.CallFinishedEvent(
                self._calls[message.tool_call_id], self._result(message, step)
            )
        elif entry.observation is not None and isinstance(message, UserMessage):
            source = entry.observation
            yield Observation.RecordedEvent(
                message, source.source, source.turn_id, source.step, source.refs
            )
        elif isinstance(message, UserMessage) and entry.is_input:
            yield MessageEvents.UserEvent(message)
        else:
            yield MessageEvents.AppendedEvent(message, entry.lifetime, entry.turn_id)

    def _answer(self, message: AssistantMessage, step: _Step) -> Iterator[DurableEvent]:
        latest = step.latest
        reply = latest.reply if latest is not None else None
        request = latest.request if latest is not None else None
        yield MessageEvents.AssistantEvent(
            message,
            request_id=(request.id if request is not None else f"{self._turn_id}:{step.number}"),
            interrupted=not step.answered,
            stop_reason=reply.stop_reason if reply is not None else None,
        )
        if latest is not None:
            yield from (output.event(self._turn_id) for output in latest.accepted)
            yield from (output.event(self._turn_id) for output in latest.rejected)
        self._calls.update((call.id, call) for call in message.tool_calls)
        progress = {call.id: call for call in latest.calls} if latest is not None else {}
        for call in message.tool_calls:
            yield from _progress(call, progress.get(call.id))

    @staticmethod
    def _result(message: ToolMessage, step: _Step | None) -> ToolResult:
        calls = step.latest.calls if step is not None and step.latest is not None else ()
        broken = any(call.id == message.tool_call_id and call.break_chain for call in calls)
        return ToolResult(
            message.content,
            message.status,
            message.exit_code,
            break_chain=broken,
            revealed_tools=message.revealed_tools,
        )


def _is_summary(message: Message) -> bool:
    return message.id.startswith("compaction:")


def _progress(call: ToolCall, progress: CallCheckpoint | None) -> Iterator[DurableEvent]:
    """What happened to a call before its result; earlier steps answered all of theirs."""
    if progress is None or progress.requested:
        yield Tool.CallRequestedEvent(call)
    if progress is not None and progress.started:
        yield Tool.ExecutionStartedEvent(call.id)
        if progress.receipt is not None:
            yield Tool.ExecutionFinishedEvent(call.id, progress.receipt)
