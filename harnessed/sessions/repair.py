from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Self

from harnessed.events import (
    ControlState,
    DurableEvent,
    Message,
    Step,
    StepOutcome,
    Tool,
    Turn,
    TurnOutcome,
)
from harnessed.models import ToolCall, ToolResult, ToolStatus
from harnessed.sessions.projections.control import RunControl


@dataclass
class InterruptedActivity:
    """Tool, step and turn activity a cancelled or resumed execution left open."""

    turn: str | None = None
    step: int | None = None
    answered: bool = False
    """Whether the open step holds a complete model answer."""
    unanswered: dict[str, ToolCall] = field(default_factory=dict)
    requested: set[str] = field(default_factory=set)
    started: set[str] = field(default_factory=set)
    executed: set[str] = field(default_factory=set)
    receipts: dict[str, ToolResult] = field(default_factory=dict)
    cancelled: set[str] = field(default_factory=set)
    batches: dict[str, str] = field(default_factory=dict)
    broken_batches: set[str] = field(default_factory=set)

    @classmethod
    def scan(cls, events: Iterable[DurableEvent]) -> Self:
        activity = cls()
        for event in events:
            activity._observe(event)
        return activity

    @property
    def resumable(self) -> bool:
        """Whether the open step only lacks the results of its tool calls."""
        return self.step is not None and self.answered

    @property
    def chain_broken(self) -> bool:
        """Whether a finished call already ended the action chain of the open calls."""
        return any(self.batches.get(call_id) in self.broken_batches for call_id in self.unanswered)

    def unconfirmed(self) -> tuple[DurableEvent, ...]:
        """Return a receipt for every execution whose outcome was never recorded."""
        return tuple(
            Tool.ExecutionFinishedEvent(
                call_id,
                ToolResult(
                    "Tool execution interrupted; external outcome is unknown",
                    ToolStatus.CANCELLED,
                ),
            )
            for call_id in sorted(self.started - self.executed)
        )

    def repairs(self, control: RunControl) -> tuple[DurableEvent, ...]:
        """Return the records that answer every open call and close the open turn."""
        records: list[DurableEvent] = [*self.unconfirmed()]
        records.extend(
            Tool.CallFinishedEvent(call, self._interrupted_result(call, control))
            for call in self.unanswered.values()
        )
        if self.turn is None:
            return tuple(records)
        if self.step is not None:
            outcome = StepOutcome.INTERRUPTED if control.paused else StepOutcome.ABORTED
            records.append(Step.EndedEvent(self.turn, self.step, outcome))
        if not control.paused:
            stopping = control.state in (ControlState.STOPPING, ControlState.STOPPED)
            reason = TurnOutcome.STOPPED if stopping and self.step is None else TurnOutcome.ABORTED
            records.append(Turn.EndedEvent(self.turn, reason))
        return tuple(records)

    def _observe(self, event: DurableEvent) -> None:
        match event:
            case Turn.StartedEvent(turn_id=turn_id):
                self.turn = turn_id
            case Step.StartedEvent(step=index):
                self.step = index
                self.answered = False
            case Message.AssistantEvent(message=message, interrupted=interrupted):
                self.answered = not interrupted
                for call in message.tool_calls:
                    self.batches[call.id] = message.id
                    self.unanswered[call.id] = call
                    self.requested.discard(call.id)
                    self._forget_execution(call.id)
            case Tool.CallRequestedEvent(call=call):
                self.requested.add(call.id)
            case Tool.CallFinishedEvent(call_id=call_id, result=result):
                self._break_batch(call_id, result)
                self.unanswered.pop(call_id, None)
            case Tool.ExecutionStartedEvent(call_id=call_id):
                self._forget_execution(call_id)
                self.started.add(call_id)
            case Tool.ExecutionFinishedEvent(call_id=call_id, result=result):
                self.executed.add(call_id)
                self.receipts[call_id] = result
                self._break_batch(call_id, result)
                if result.status is ToolStatus.CANCELLED:
                    self.cancelled.add(call_id)
            case Step.EndedEvent():
                self.step = None
            case Turn.EndedEvent():
                self.turn = None

    def _forget_execution(self, call_id: str) -> None:
        """A reused call ID or a repeated execution starts without earlier receipts."""
        self.started.discard(call_id)
        self.executed.discard(call_id)
        self.cancelled.discard(call_id)
        self.receipts.pop(call_id, None)

    def _break_batch(self, call_id: str, result: ToolResult) -> None:
        if result.break_chain and call_id in self.batches:
            self.broken_batches.add(self.batches[call_id])

    def _interrupted_result(self, call: ToolCall, control: RunControl) -> ToolResult:
        if call.id not in self.started and self.batches.get(call.id) in self.broken_batches:
            return ToolResult(
                "Skipped because an earlier tool ended this action chain", ToolStatus.SKIPPED
            )
        if call.id in self.executed and call.id not in self.cancelled:
            return ToolResult.error(
                "Tool execution finished, but result review was interrupted. "
                "The raw result is retained in tool.execution.finished for inspection. "
                "Do not repeat the action solely to recover its result."
            )
        message = "Tool execution interrupted" if control.paused else "Tool execution aborted"
        if call.id in self.started:
            message += "; external outcome is unknown. Inspect external state before retrying."
        status = ToolStatus.CANCELLED if call.id in self.started else ToolStatus.ERROR
        return ToolResult(message, status)
