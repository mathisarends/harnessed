from dataclasses import dataclass, field
from typing import Self

from harnessed.events import (
    AssistantMessageEvent,
    ControlState,
    RecordedEvent,
    StepEndedEvent,
    StepOutcome,
    StepStartedEvent,
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
    ToolExecutionFinishedEvent,
    ToolExecutionStartedEvent,
    TurnEndedEvent,
    TurnOutcome,
    TurnStartedEvent,
)
from harnessed.models import ToolCall, ToolResult, ToolStatus
from harnessed.sessions.projections.control import RunControl

from .reopening import RestoredTurn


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
    retryable: set[str] = field(default_factory=set)
    """Started calls whose tool allowed running them again when they started."""
    receipts: dict[str, ToolResult] = field(default_factory=dict)
    batches: dict[str, str] = field(default_factory=dict)
    broken_batches: set[str] = field(default_factory=set)

    @classmethod
    def restore(cls, saved: RestoredTurn) -> Self:
        turn = saved.checkpoint
        activity = cls(turn=turn.start.turn_id)
        step = turn.latest
        if step is None or step.outcome is not None:
            return activity
        activity.step = step.number
        answer = saved.answers[-1]
        if step.reply is None or answer is None:
            return activity
        activity.answered = not step.reply.interrupted
        for call, state in zip(answer.tool_calls, step.calls, strict=True):
            if state.break_chain:
                activity.broken_batches.add(answer.id)
            if state.finished:
                continue
            activity.batches[call.id] = answer.id
            activity.unanswered[call.id] = call
            if state.requested:
                activity.requested.add(call.id)
            if state.started:
                activity.started.add(call.id)
            if state.retryable:
                activity.retryable.add(call.id)
            if state.receipt is not None:
                activity._receipt(call.id, state.receipt)
        return activity

    @property
    def resumable(self) -> bool:
        """Whether the open step only lacks the results of its tool calls."""
        return self.step is not None and self.answered

    @property
    def chain_broken(self) -> bool:
        """Whether a finished call already ended the action chain of the open calls."""
        return any(self.batches.get(call_id) in self.broken_batches for call_id in self.unanswered)

    def execution_pending(self, call_id: str) -> bool:
        return call_id in self.started and call_id not in self.receipts

    def unconfirmed(self) -> tuple[RecordedEvent, ...]:
        """Return a receipt for every execution whose outcome was never recorded."""
        return tuple(
            ToolExecutionFinishedEvent(
                call_id,
                ToolResult(
                    "Tool execution interrupted; external outcome is unknown",
                    ToolStatus.UNKNOWN,
                ),
            )
            for call_id in sorted(self.started - self.receipts.keys())
        )

    def repairs(self, control: RunControl) -> tuple[RecordedEvent, ...]:
        """Return the records that answer every open call and close the open turn."""
        records: list[RecordedEvent] = [*self.unconfirmed()]
        records.extend(
            ToolCallFinishedEvent(call, self._interrupted_result(call, control))
            for call in self.unanswered.values()
        )
        if self.turn is None:
            return tuple(records)
        if self.step is not None:
            outcome = StepOutcome.INTERRUPTED if control.paused else StepOutcome.ABORTED
            records.append(StepEndedEvent(self.turn, self.step, outcome))
        if not control.paused:
            stopping = control.state in (ControlState.STOPPING, ControlState.STOPPED)
            reason = TurnOutcome.STOPPED if stopping and self.step is None else TurnOutcome.ABORTED
            records.append(TurnEndedEvent(self.turn, reason))
        return tuple(records)

    def apply(self, event: RecordedEvent) -> None:
        match event:
            case TurnStartedEvent(turn_id=turn_id):
                self.turn = turn_id
            case StepStartedEvent(step=index):
                self.step = index
                self.answered = False
            case AssistantMessageEvent(message=message, interrupted=interrupted):
                self.answered = not interrupted
                for call in message.tool_calls:
                    self.batches[call.id] = message.id
                    self.unanswered[call.id] = call
                    self.requested.discard(call.id)
                    self._forget_execution(call.id)
            case ToolCallRequestedEvent(call=call):
                self.requested.add(call.id)
            case ToolCallFinishedEvent(call_id=call_id, result=result):
                self._break_batch(call_id, result)
                self.unanswered.pop(call_id, None)
                self.batches.pop(call_id, None)
                self.requested.discard(call_id)
                self._forget_execution(call_id)
            case ToolExecutionStartedEvent(call_id=call_id, retryable=retryable):
                self._forget_execution(call_id)
                self.started.add(call_id)
                if retryable:
                    self.retryable.add(call_id)
            case ToolExecutionFinishedEvent(call_id=call_id, result=result):
                self._receipt(call_id, result)
            case StepEndedEvent():
                self.step = None
            case TurnEndedEvent():
                self.turn = None

    def _receipt(self, call_id: str, result: ToolResult) -> None:
        self.receipts[call_id] = result
        self._break_batch(call_id, result)

    def _forget_execution(self, call_id: str) -> None:
        """A reused call ID or a repeated execution starts without earlier receipts."""
        self.started.discard(call_id)
        self.retryable.discard(call_id)
        self.receipts.pop(call_id, None)

    def _break_batch(self, call_id: str, result: ToolResult) -> None:
        if result.break_chain and call_id in self.batches:
            self.broken_batches.add(self.batches[call_id])

    def _interrupted_result(self, call: ToolCall, control: RunControl) -> ToolResult:
        if call.id not in self.started and self.batches.get(call.id) in self.broken_batches:
            return ToolResult(
                "Skipped because an earlier tool ended this action chain", ToolStatus.SKIPPED
            )
        receipt = self.receipts.get(call.id)
        if receipt is not None and receipt.status is ToolStatus.CANCELLED:
            # The tool acknowledged its cancellation before the process stopped.
            return receipt
        if receipt is not None and receipt.status is not ToolStatus.UNKNOWN:
            return ToolResult.error(
                "Tool execution finished, but result review was interrupted. "
                "The raw result is retained in tool.execution.finished for inspection. "
                "Do not repeat the action solely to recover its result."
            )
        message = "Tool execution interrupted" if control.paused else "Tool execution aborted"
        if call.id not in self.started:
            return ToolResult(message, ToolStatus.ERROR)
        return ToolResult(
            f"{message}; external outcome is unknown. Inspect external state before retrying.",
            ToolStatus.UNKNOWN,
        )
