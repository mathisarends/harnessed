from typing import Self

from harnessed.events import (
    AssistantMessageEvent,
    ControlState,
    RecordedEvent,
    StepEndedEvent,
    StepOutcome,
    StepStartedEvent,
    StepToolsSelectedEvent,
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
    ToolExecutionFinishedEvent,
    ToolExecutionStartedEvent,
    TurnEndedEvent,
    TurnOutcome,
    TurnStartedEvent,
)
from harnessed.models import ToolCall, ToolResult, ToolStatus

from .nested import NestedCallLedger
from .projections.control import RunControl
from .reopening import RestoredTurn


class InterruptedActivity:
    def __init__(self, turn: str | None = None) -> None:
        self.turn = turn
        self.step: int | None = None
        self.answered = False
        self.unanswered: dict[str, ToolCall] = {}
        self.requested: set[str] = set()
        self.started: set[str] = set()
        self.retryable: set[str] = set()
        self.receipts: dict[str, ToolResult] = {}
        self.batches: dict[str, str] = {}
        self.broken_batches: set[str] = set()
        self.nested = NestedCallLedger()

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
        activity.nested = NestedCallLedger.restore(step.calls)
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
        return self.step is not None and self.answered

    @property
    def chain_broken(self) -> bool:
        return any(self.batches.get(call_id) in self.broken_batches for call_id in self.unanswered)

    def execution_pending(self, call_id: str) -> bool:
        if self.nested.running(call_id):
            return True
        return call_id in self.started and call_id not in self.receipts

    def direct_call(self, call_id: str) -> str:
        return self.nested.root(call_id)

    def nested_call_unfinished(self, call_id: str) -> bool:
        return self.nested.unfinished(call_id)

    def nested_call_report(self, call_id: str) -> str | None:
        return self.nested.report(call_id)

    def may_repeat(self, call_id: str) -> bool:
        return call_id in self.retryable and self.nested.repeatable(call_id)

    def unknown_outcome(self, call_id: str, message: str) -> ToolResult:
        result = ToolResult(message, ToolStatus.UNKNOWN)
        report = self.nested.report(call_id)
        return result if report is None else result.with_note(report)

    def repairs(self, control: RunControl) -> tuple[RecordedEvent, ...]:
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

    def unconfirmed(self) -> tuple[RecordedEvent, ...]:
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

    def apply(self, event: RecordedEvent) -> None:
        if not self.nested.observe(event):
            self._apply(event)

    def _apply(self, event: RecordedEvent) -> None:
        match event:
            case TurnStartedEvent(turn_id=turn_id):
                self.turn = turn_id
            case StepStartedEvent(step=index):
                self.step = index
                self.answered = False
            case AssistantMessageEvent(message=message) | StepToolsSelectedEvent(message=message):
                self.answered = isinstance(event, StepToolsSelectedEvent) or not event.interrupted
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
        self.started.discard(call_id)
        self.retryable.discard(call_id)
        self.receipts.pop(call_id, None)
        self.nested.forget(call_id)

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
        return self.unknown_outcome(
            call.id,
            f"{message}; external outcome is unknown. Inspect external state before retrying.",
        )
