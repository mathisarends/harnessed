from collections.abc import Iterable
from dataclasses import replace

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
    ToolCallRequestedEvent,
    ToolExecutionFinishedEvent,
    ToolExecutionStartedEvent,
    TurnEndedEvent,
    TurnStartedEvent,
)
from harnessed.models import AssetRef, MemoryAssets, sum_usage
from harnessed.models.messages import Content

from .checkpoint import (
    CallCheckpoint,
    EarlierStep,
    ReplyCheckpoint,
    RequestCheckpoint,
    SessionCheckpoint,
    StepCheckpoint,
    StoredMessage,
    TurnCheckpoint,
)
from .files import MemoryFiles
from .nested import NestedCallLedger
from .records import AcceptedOutput, RejectedOutput, TurnStart
from .state import HistoryEntry, image_refs, images


class TurnRecorder:
    def __init__(self, checkpoint: TurnCheckpoint | None = None) -> None:
        self._turn: TurnCheckpoint | None = None
        self._earlier: list[EarlierStep] = []
        self._latest: StepCheckpoint | None = None
        self._calls: dict[str, CallCheckpoint] = {}
        self._nested = NestedCallLedger()
        self._reset(checkpoint)

    def capture(self, *, active_seconds: float) -> TurnCheckpoint | None:
        if self._turn is None:
            return None
        return replace(
            self._turn,
            earlier=tuple(self._earlier),
            latest=self._step(),
            active_seconds=active_seconds,
        )

    def content(self) -> Iterable[Content]:
        return [
            call.receipt.content
            for call in self._calls.values()
            if call.receipt is not None and not call.finished
        ]

    def observe(self, event: RecordedEvent, position: int) -> None:
        match event:
            case TurnStartedEvent():
                self._reset(TurnCheckpoint(TurnStart.of(event)))
            case TurnEndedEvent():
                self._reset(None)
            case ModelUsageRecordedEvent(usage=usage) if self._turn is not None:
                spent = (usage,) if self._turn.usage is None else (self._turn.usage, usage)
                self._turn = replace(self._turn, usage=sum_usage(spent))
            case _ if self._turn is not None:
                self._observe_step(event, position)

    def _reset(self, checkpoint: TurnCheckpoint | None) -> None:
        latest = checkpoint.latest if checkpoint is not None else None
        self._turn = checkpoint
        self._earlier = list(checkpoint.earlier) if checkpoint is not None else []
        self._latest = latest
        calls = latest.calls if latest is not None else ()
        self._calls = {call.id: call for call in calls}
        self._nested = NestedCallLedger.restore(calls)

    def _observe_step(self, event: RecordedEvent, position: int) -> None:
        if isinstance(event, StepStartedEvent):
            self._close_latest()
            self._latest = StepCheckpoint(event.step, position)
            return
        step = self._latest
        if step is None:
            return
        match event:
            case ModelRequestedEvent():
                assert self._turn is not None
                self._turn = replace(self._turn, model_requests=self._turn.model_requests + 1)
                self._latest = replace(step, request=RequestCheckpoint.of(event))
            case AssistantMessageEvent(message=message):
                reply = ReplyCheckpoint(
                    message.id, stop_reason=event.stop_reason, interrupted=event.interrupted
                )
                self._latest = replace(step, reply=reply)
                self._calls = {call.id: CallCheckpoint(call.id) for call in message.tool_calls}
                self._nested = NestedCallLedger()
            case OutputValidatedEvent():
                self._latest = replace(step, accepted=(*step.accepted, AcceptedOutput.of(event)))
            case OutputValidationFailedEvent():
                assert self._turn is not None
                self._turn = replace(self._turn, output_failures=event.attempt)
                self._latest = replace(step, rejected=(*step.rejected, RejectedOutput.of(event)))
            case StepEndedEvent(reason=reason):
                self._latest = replace(step, outcome=reason)
            case _:
                self._observe_call(event)

    def _observe_call(self, event: RecordedEvent) -> None:
        if self._nested.observe(event):
            return
        match event:
            case ToolCallRequestedEvent(call=call):
                self._update(call.id, requested=True)
            case ToolExecutionStartedEvent(call_id=call_id, retryable=retryable):
                self._nested.forget(call_id)
                self._update(call_id, started=True, retryable=retryable, receipt=None)
            case ToolExecutionFinishedEvent(call_id=call_id, result=result):
                self._nested.forget(call_id)
                self._update(call_id, receipt=result)
            case ToolCallFinishedEvent(call_id=call_id, result=result):
                self._nested.forget(call_id)
                self._update(call_id, receipt=None, finished=True, break_chain=result.break_chain)

    def _update(self, call_id: str, **changes: object) -> None:
        call = self._calls.get(call_id)
        if call is not None:
            self._calls[call_id] = replace(call, **changes)

    def _close_latest(self) -> None:
        step = self._latest
        if step is not None:
            answered = step.reply is not None and not step.reply.interrupted
            outcome = step.outcome if step.outcome is not None else StepOutcome.INTERRUPTED
            self._earlier.append(EarlierStep(step.start, outcome, answered))
        self._calls = {}
        self._nested = NestedCallLedger()

    def _step(self) -> StepCheckpoint | None:
        if self._latest is None:
            return None
        calls = tuple(
            replace(call, nested=self._nested.below(call.id)) for call in self._calls.values()
        )
        return replace(self._latest, calls=calls)


class SessionRecorder:
    def __init__(self, assets: MemoryAssets, files: MemoryFiles) -> None:
        self.turn = TurnRecorder()
        self.imported_instructions: tuple[str, ...] = ()
        self._assets = assets
        self._files = files
        self._pending: list[StoredMessage] = []
        self._known_assets: set[AssetRef] = set()
        self._known_files: set[str] = set()

    @property
    def pending(self) -> tuple[StoredMessage, ...]:
        return tuple(self._pending)

    def restore(self, checkpoint: SessionCheckpoint, stored: Iterable[StoredMessage]) -> None:
        self.turn = TurnRecorder(checkpoint.turn)
        self.imported_instructions = checkpoint.user_instructions
        for message in stored:
            self._known_assets.update(value.ref for value in message.assets)
            self._known_files.update(value.key for value in message.files)

    def add(self, entry: HistoryEntry, *, instruction: str | None = None) -> None:
        refs = image_refs((entry,)) - self._known_assets
        keys = {ref.path for ref in entry.resources} - self._known_files
        self._known_assets |= refs
        self._known_files |= keys
        self._pending.append(
            StoredMessage(
                entry.position,
                entry.message,
                entry.turn_id,
                lifetime=entry.lifetime,
                observation=entry.observation,
                resources=entry.resources,
                is_input=entry.is_input,
                summary=entry.summary,
                instructions=entry.instructions,
                user_instruction=instruction,
                assets=self._assets.snapshot(refs),
                files=self._files.snapshot(keys),
            )
        )

    def written(self) -> None:
        self._pending.clear()

    def observe_turn(self, event: RecordedEvent, position: int) -> None:
        self.turn.observe(event, position)

    def turn_images(self) -> set[AssetRef]:
        return images(self.turn.content())

    def unstored_images(self, queued: Iterable[Content]) -> set[AssetRef]:
        return images((*queued, *self.turn.content())) - self._known_assets
