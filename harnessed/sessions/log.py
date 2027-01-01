import asyncio
import hashlib
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from typing import cast

from harnessed.errors import (
    DeclarationError,
    RecordError,
    RunUnavailable,
    SessionFormatError,
    SessionStateError,
)
from harnessed.events import (
    ApprovalResolvedEvent,
    ApprovalStatus,
    AssistantMessageEvent,
    CompactionAppliedEvent,
    ControlState,
    InboxAddedEvent,
    InboxMode,
    InboxRemovalReason,
    InboxRemovedEvent,
    IncludedObservation,
    InstructionUpdate,
    MessageAppendedEvent,
    ModelRequestFailedEvent,
    ModelRequestOutcome,
    ObservationRecordedEvent,
    RecordedEvent,
    SessionControlChangedEvent,
    StepToolsSelectedEvent,
    SubagentFinishedEvent,
    SubagentStatus,
    ToolCallFinishedEvent,
    ToolExecutionFinishedEvent,
    TransientEvent,
    TurnEndedEvent,
    TurnOutcome,
    TurnStartedEvent,
    UserMessageEvent,
)
from harnessed.events.registry import EventRegistry
from harnessed.kernel import Scope
from harnessed.models import (
    AssetStore,
    AssistantMessage,
    JSONValue,
    MemoryAssets,
    Message,
    ModelRequest,
    ModelUsage,
    OutputSchema,
    SpillRef,
    ToolMessage,
    UserMessage,
    sum_usage,
)

from .budgets import TokenLedger
from .checkpoint import SessionCheckpoint, StepSpan, TurnSpan
from .commit import CommitCapture, CommitDelivery
from .files import MemoryFiles
from .history import (
    WorkingHistory,
    derive_messages as derive_messages,
    derive_requests as derive_requests,
)
from .hooks import SessionAppended, SessionPublished
from .images import SessionImages
from .observers import LogObservers
from .projections import ChildSession, delegation_runs
from .projections.approvals import Approval, ApprovalProjection, ApprovalState
from .projections.children import ChildProjection
from .projections.control import RunControl
from .projections.inbox import Inbox, InboxProjection
from .projections.requests import RequestProjection
from .projections.turns import Turn, TurnProjection
from .recorder import SessionRecorder
from .records import ParentLink, QueuedInput
from .repair import InterruptedActivity
from .state import (
    HistoryEntry,
    HistoryStep,
    HistoryTurn,
    SessionState,
    image_refs,
    images,
    instruction_updates,
    renumbered,
    resource_refs,
    validate_conversation_message_id,
)
from .store import SessionStore, StoredConversation
from .turn_time import TurnTime


class SessionLog:
    def __init__(
        self,
        session_id: str,
        *,
        scope: Scope | None = None,
        state: SessionState | None = None,
        files: MemoryFiles | None = None,
        registry: EventRegistry | None = None,
        assets: MemoryAssets | None = None,
        store: SessionStore | None = None,
        commit_timeout_seconds: float | None = None,
    ) -> None:
        state = _opening_state(state)
        self.registry = _event_registry(scope, registry)
        self.id = session_id
        self.scope = scope
        self._events: list[RecordedEvent] = []
        self._snapshot: tuple[RecordedEvent, ...] | None = None
        self._last: dict[type[RecordedEvent], tuple[int, RecordedEvent]] = {}
        self._files = _session_files(files, state)
        self._assets = _session_assets(assets, state)
        self._images = SessionImages(self._assets)
        self._observers = LogObservers()
        self._lock = asyncio.Lock()
        self._repair_lock = asyncio.Lock()
        self.turn_time = TurnTime()
        self._inbox = InboxProjection()
        self.budget = TokenLedger(None)
        self._notification_budgets: dict[str, TokenLedger] = {}
        self._approvals = ApprovalProjection()
        self._control = RunControl()
        self._requests = RequestProjection()
        self._turns = TurnProjection()
        self._children = ChildProjection(state.children, state.parent)
        self._turn_boundaries = [(turn.boundary, turn.id) for turn in state.turns]
        self._known_turns = {turn.id for turn in state.turns}
        self._user_instructions = list(state.user_instructions)
        self._history = WorkingHistory(state)
        self._sequence = 0
        self._compacted_through = state.compacted_through
        self._preserved_turns = state.preserved_turns
        self._uncompacted_turns = state.turns_since_compaction
        self._closed_count = len(self._turn_boundaries)
        self.store = store
        self._commits = _commit_delivery(store, commit_timeout_seconds)
        self._recorder = self._open_recorder(state)
        self.activity = InterruptedActivity()
        self._cached_state: SessionState | None = None
        self._turn_input: InboxAddedEvent | None = None

    @property
    def persistent(self) -> bool:
        return self._commits is not None

    @property
    def persistence_failed(self) -> bool:
        return self._commits is not None and self._commits.failed

    def check_persistence(self) -> None:
        if self._commits is not None:
            self._commits.check()

    @property
    def commit_timeout_seconds(self) -> float | None:
        return self._commits.timeout_seconds if self._commits is not None else None

    async def close_persistence(self) -> None:
        if self._commits is not None:
            self._commits.close()
            if not self._commits.failed:
                await self.flush()

    async def flush(self) -> None:
        if self._commits is None:
            return
        self._commits.check_reentry()
        task = asyncio.create_task(self._deliver())
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
        task.result()
        if cancelled:
            raise asyncio.CancelledError

    def _open_recorder(self, state: SessionState) -> SessionRecorder | None:
        if self.store is None:
            return None
        recorder = SessionRecorder(self._assets, self._files)
        recorder.imported_instructions = state.user_instructions
        for entry in self._history.take_added():
            recorder.add(entry)
        return recorder

    def restore(
        self,
        conversation: StoredConversation,
        *,
        output_schema: Callable[[str], OutputSchema],
    ) -> None:
        checkpoint = conversation.checkpoint
        self._user_instructions = list(conversation.user_instructions)
        self._history.restore(conversation)
        self._children = ChildProjection(checkpoint.children, checkpoint.parent)
        self._turn_boundaries = [
            (turn.boundary, turn.id) for turn in checkpoint.turns if turn.boundary is not None
        ]
        self._known_turns = {turn.id for turn in checkpoint.turns}
        self._closed_count = len(self._turn_boundaries)
        self._uncompacted_turns = checkpoint.turns_since_compaction
        self._compacted_through = checkpoint.compacted_through
        self._preserved_turns = checkpoint.preserved_turns
        self._control = RunControl(checkpoint.control, checkpoint.keep_inbox)
        for item in checkpoint.inbox:
            self._inbox.apply(item.event(_schema(item.output_type, output_schema)))
        for grant in checkpoint.grants:
            self._approvals.apply(Approval(grant.request(), grant.resolution()))
        for pending in checkpoint.pending_approvals:
            self._approvals.apply(Approval(pending.request()))
        saved = conversation.turn
        if saved is not None:
            start = saved.checkpoint.start
            _schema(start.output_type, output_schema)
            self._known_turns.add(start.turn_id)
            self._turn_input = self._inbox.get(start.input_id or "")
            self._turns.restore(saved)
            self._requests.restore(saved.checkpoint)
            self.turn_time.restore(saved.checkpoint.active_seconds)
            self.activity = InterruptedActivity.restore(saved)
        if self._recorder is not None:
            self._recorder.restore(checkpoint, conversation.stored)
            for message in conversation.added:
                self._recorder.add(message)
        self._check_files()
        self._retain_resources()

    def checkpoint(self) -> SessionCheckpoint:
        recorder = self._recorder
        if recorder is None:
            raise SessionStateError("Only a session with a store has a checkpoint")
        images = recorder.unstored_images(item.message.content for item in self._inbox.pending)
        return SessionCheckpoint(
            self.id,
            next_position=self._history.next_position,
            turns=self._turn_spans(),
            turns_since_compaction=self._uncompacted_turns,
            compacted_through=self._compacted_through,
            retained=self._history.retained_before(self._compacted_through),
            preserved_turns=self._preserved_turns,
            observation_limit=self._history.max_observations,
            expired_files=self._history.expired,
            user_instructions=recorder.imported_instructions,
            plugin_values=self.plugin_values,
            control=self._control.state,
            keep_inbox=self._control.keep_inbox,
            inbox=tuple(QueuedInput.of(item) for item in self._inbox.pending),
            pending_approvals=self.approvals.pending_records,
            grants=self.approvals.grant_records,
            children=self.children,
            parent=self.parent,
            turn=recorder.turn.capture(active_seconds=self.turn_time.spent_seconds),
            assets=self._assets.snapshot(images),
        )

    def _check_files(self) -> None:
        files = {value.key: value.text for value in self._files.snapshot()}
        for ref in self.resources:
            text = files.get(ref.path)
            if text is None or hashlib.sha256(text.encode("utf-8")).hexdigest() != ref.sha256:
                raise SessionFormatError("Stored text resource integrity check failed")

    def _turn_spans(self) -> tuple[TurnSpan, ...]:
        steps: dict[str, list[StepSpan]] = {}
        for step in self._history.completed_steps:
            steps.setdefault(step.turn_id, []).append(StepSpan(step.start, step.boundary))
        turns = [(turn, boundary) for boundary, turn in self._turn_boundaries]
        if self.open_turn is not None:
            turns.append((self.open_turn.id, None))
        return tuple(
            TurnSpan(turn, boundary, tuple(steps.get(turn, ()))) for turn, boundary in turns
        )

    @property
    def compacted_through(self) -> int:
        return self._compacted_through

    def _capture(self) -> CommitCapture:
        assert self._recorder is not None
        return CommitCapture(self._recorder.pending, self.checkpoint())

    async def _deliver(self) -> None:
        async with self._lock:
            await self._hand_over()

    async def _append(
        self,
        event: RecordedEvent,
        *,
        during_run: str | None = None,
        expected_turn: str | None = None,
        expected_input: InboxAddedEvent | None = None,
    ) -> tuple[SessionAppended, ...]:
        async with self._lock:
            self.registry.validate(event)
            self.check_persistence()
            if isinstance(
                event,
                InboxAddedEvent
                | MessageAppendedEvent
                | UserMessageEvent
                | ObservationRecordedEvent,
            ):
                validate_conversation_message_id(event.message.id)
            if (
                isinstance(event, MessageAppendedEvent)
                and isinstance(event.message, UserMessage)
                and self._inbox.queued(event.message.id)
            ):
                raise RecordError(
                    f"Cannot append a user message with a queued inbox id: {event.message.id}"
                )
            event = await self._images.retain_event(event)
            self._check_preconditions(
                event,
                during_run=during_run,
                expected_turn=expected_turn,
                expected_input=expected_input,
            )
            self._inbox.validate(event)
            approval = self._approvals.transition(event)
            self._turns.validate(event)
            self._children.validate(event)
            rejected_input = None
            if isinstance(event, TurnEndedEvent):
                turn = self.current_turn()
                event = replace(event, usage=turn.usage)
                rejected_input = self._reject_turn_input(turn.start.input_id, event.reason)
            seq = self._sequence
            if isinstance(event, TurnStartedEvent):
                self._turn_input = self._inbox.get(event.input_id or "")
            if isinstance(event, CompactionAppliedEvent):
                self._validate_compaction(event)
            self._project(event, seq, approval)
            self.registry.validate(event)
            item = SessionAppended(self, event)
            appended = (item,) if rejected_input is None else (rejected_input, item)
            await self._deliver_appended(appended)
            return appended

    async def _deliver_appended(self, appended: tuple[SessionAppended, ...]) -> None:
        if self._commits is not None:
            barrier = False
            for item in appended:
                if self._commits.record(item.event):
                    barrier = True
            if barrier:
                await self._hand_over()
        for item in appended:
            self._observers.notify(item.event)

    async def _hand_over(self) -> None:
        if self._commits is None or self._recorder is None:
            return
        if await self._commits.deliver(self._capture):
            self._recorder.written()

    @property
    def preserved_turns(self) -> tuple[str, ...]:
        return self._preserved_turns

    @property
    def files(self) -> MemoryFiles:
        return self._files

    def close_resources(self) -> None:
        self._cached_state = None
        self._images.clear()
        self._assets.clear()
        self._files.clear()

    @property
    def assets(self) -> AssetStore:
        return self._assets

    async def resolve_request(self, request: ModelRequest) -> ModelRequest:
        return await self._images.resolve(request)

    async def retain_message[M: Message](self, message: M) -> M:
        return await self._images.retain_message(message)

    async def retain_request(self, request: ModelRequest) -> ModelRequest:
        return await self._images.retain_request(request)

    @property
    def completed_steps(self) -> tuple[HistoryStep, ...]:
        return tuple(self._history.completed_steps)

    @property
    def imported_history_boundary(self) -> int:
        return self._history.imported_boundary

    def review_instructions(self) -> tuple[str, ...]:
        pending = self.inbox.next_step
        return (
            *self._user_instructions,
            *(item.user_instruction for item in pending if item.user_instruction is not None),
        )

    def history_entries(self) -> tuple[HistoryEntry, ...]:
        return self._history.items()

    def stable_messages(self, messages: tuple[Message, ...]) -> int:
        return self._history.stable_messages(messages)

    @property
    def instruction_updates(self) -> dict[str, InstructionUpdate]:
        latest = instruction_updates(self._history.items())
        return {
            source: entry.instructions
            for source, entry in latest.items()
            if entry.instructions is not None
        }

    @property
    def events(self) -> tuple[RecordedEvent, ...]:
        if self._snapshot is None:
            self._snapshot = tuple(self._events)
        return self._snapshot

    @property
    def closed_turn_count(self) -> int:
        return self._closed_count

    @property
    def plugin_values(self) -> dict[str, JSONValue]:
        return self._history.plugin_values.copy()

    @property
    def resources(self) -> tuple[SpillRef, ...]:
        return tuple(dict.fromkeys(resource_refs(self._history.items())))

    def fork_conversation(self, call_id: str) -> SessionState:
        history = self._history.fork_entries(self.activity.direct_call(call_id))
        keys = {ref.path for ref in resource_refs(history)}
        summarized = next((entry.position for entry in history if entry.summary), 0)
        return SessionState(
            history=history,
            compacted_through=summarized,
            assets=self._assets.snapshot(image_refs(history)),
            files=self._files.snapshot(keys),
        )

    def state(self) -> SessionState:
        turn = self.open_turn
        entries = self._history.settled()
        keys = {ref.path for ref in resource_refs(entries)}
        assets = self._assets.snapshot(image_refs(entries))
        files = self._files.snapshot(keys)
        cached = self._cached_state
        if cached is not None and cached.files == files and cached.assets == assets:
            return cached
        turns = [HistoryTurn(turn_id, boundary) for boundary, turn_id in self._turn_boundaries]
        if turn is not None:
            recorded = [entry.position for entry in entries if entry.turn_id == turn.id]
            if recorded:
                turns.append(HistoryTurn(turn.id, max(recorded) + 1))
        known = {item.id for item in turns}
        self._cached_state = SessionState(
            history=entries,
            user_instructions=tuple(self._user_instructions),
            plugin_values=self.plugin_values,
            turns=tuple(turns),
            steps=tuple(step for step in self._history.completed_steps if step.turn_id in known),
            turns_since_compaction=self._uncompacted_turns,
            compacted_through=self._compacted_through,
            preserved_turns=tuple(item for item in self._preserved_turns if item in known),
            observation_limit=self._history.max_observations,
            assets=assets,
            files=files,
            children=self.children,
            parent=self.parent,
        )
        return self._cached_state

    @property
    def model_request_count(self) -> int:
        return self._requests.model_request_count

    @property
    def usage(self) -> ModelUsage:
        return self._requests.usage

    @property
    def children(self) -> tuple[ChildSession, ...]:
        return self._children.snapshot()

    @property
    def parent(self) -> ParentLink | None:
        return self._children.parent

    @property
    def tree_usage(self) -> ModelUsage:
        return sum_usage((self.usage, *(run.usage for run in delegation_runs(self.children))))

    @property
    def active_budget(self) -> TokenLedger | None:
        if self.open_turn is None or self.budget.snapshot is None:
            return None
        return self.budget

    def spend_tokens(self, tokens: int) -> None:
        self.budget.record(tokens)

    def conclude_budget(self) -> None:
        self.budget.conclude()

    def bind_notification(self, message_id: str, budget: TokenLedger) -> None:
        self._notification_budgets[message_id] = budget

    def notification_budget(self, message_id: str | None) -> TokenLedger | None:
        return self._notification_budgets.get(message_id) if message_id is not None else None

    def _release_turn(self) -> None:
        self._events.clear()
        self.activity = InterruptedActivity()
        self._snapshot = None
        self._turns.release_closed()
        self._requests.release_turn()
        self._approvals.release_turn()
        self._retain_resources()

    def _reject_turn_input(
        self, input_id: str | None, outcome: TurnOutcome
    ) -> SessionAppended | None:
        if input_id is None:
            return None
        if outcome not in (TurnOutcome.REJECTED, TurnOutcome.TIMEOUT):
            return None
        pending = self._inbox.get(input_id)
        if pending is None or pending is not self._turn_input:
            return None
        removed = InboxRemovedEvent(input_id, InboxRemovalReason.REJECTED)
        self.registry.validate(removed)
        seq = self._sequence
        self._project(removed, seq, None)
        return SessionAppended(self, removed)

    def _project(self, event: RecordedEvent, seq: int, approval: Approval | None) -> None:
        if not isinstance(event, SessionControlChangedEvent | InboxAddedEvent | InboxRemovedEvent):
            self._cached_state = None
        self._sequence += 1
        self._events.append(event)
        self._last[type(event)] = (seq, event)
        self._snapshot = None
        self._turns.apply(event)
        self.activity.apply(event)
        self._children.apply(event)
        if isinstance(event, InboxRemovedEvent):
            self._notification_budgets.pop(event.message_id, None)
        match event:
            case TurnStartedEvent():
                self._known_turns.add(event.turn_id)
            case TurnEndedEvent():
                self._turn_input = None
                self._turn_boundaries.append((self._history.next_position, event.turn_id))
                self._closed_count += 1
                self._uncompacted_turns += 1
            case _:
                pass
        instruction = None
        if isinstance(event, UserMessageEvent):
            self._notification_budgets.pop(event.message.id, None)
            original = self._inbox.get(event.message.id)
            instruction = original.user_instruction if original is not None else None
            if instruction is not None:
                self._user_instructions.append(instruction)
        self._history.apply(event)
        added = self._history.take_added()
        if self._recorder is not None:
            self._recorder.observe_turn(event, self._history.next_position)
            for entry in added:
                self._recorder.add(entry, instruction=instruction)
        if isinstance(event, CompactionAppliedEvent):
            self._apply_compaction(event)
        self._requests.apply(event)
        self._inbox.apply(event)
        if approval is not None:
            self._approvals.apply(approval)
        if isinstance(event, SessionControlChangedEvent):
            self._control = RunControl(event.state, event.keep_inbox)

    def _apply_compaction(self, event: CompactionAppliedEvent) -> None:
        self._compacted_through = event.through
        self._preserved_turns = event.preserve_turns
        self._uncompacted_turns = 0
        active = {entry.turn_id for entry in self._history.items()}
        self._turn_boundaries = [
            (boundary, turn) for boundary, turn in self._turn_boundaries if turn in active
        ]
        self._known_turns = {turn for _, turn in self._turn_boundaries}
        if self.open_turn is not None:
            self._known_turns.add(self.open_turn.id)
        self._last = {
            kind: record
            for kind, record in self._last.items()
            if kind in (CompactionAppliedEvent, SessionControlChangedEvent)
        }
        self._retain_resources()

    def _retain_resources(self) -> None:
        entries = self._history.items()
        refs = image_refs(entries)
        refs |= images(event.message.content for event in self._inbox.pending)
        if self._recorder is not None:
            refs |= self._recorder.turn_images()
        self._assets.retain(refs)
        paths = {ref.path for ref in resource_refs(entries)}
        self._files.retain(paths)
        self._images.clear()

    def subscribe(
        self, *, transient: bool = False, buffer_size: int = 256
    ) -> AsyncIterator[RecordedEvent | TransientEvent]:
        return self._observers.subscribe(transient=transient, buffer_size=buffer_size)

    def __len__(self) -> int:
        return self._sequence

    def finish_subscriptions(self) -> None:
        self._observers.finish()

    @property
    def uncompacted_turn_count(self) -> int:
        return self._uncompacted_turns

    def last[E: RecordedEvent](self, kind: type[E]) -> E | None:
        indexed = self._last.get(kind)
        return cast(E, indexed[1]) if indexed is not None else None

    def since[E: RecordedEvent](self, kind: type[E]) -> tuple[RecordedEvent, ...]:
        indexed = self._last.get(kind)
        start = indexed[0] + 1 - (self._sequence - len(self._events)) if indexed else 0
        return tuple(self._events[max(0, start) :])

    @property
    def messages(self) -> tuple[Message, ...]:
        return self._history.snapshot()

    @property
    def requests(self) -> tuple[ModelRequest, ...]:
        return self._requests.requests

    def request(self, request_id: str) -> ModelRequest | None:
        return self._requests.request(request_id)

    def included_observations(self, request: ModelRequest) -> tuple[IncludedObservation, ...]:
        return self._history.included_observations(request.messages)

    def request_finished(self, request_id: str) -> bool:
        return self._requests.finished(request_id)

    def execution_pending(self, call_id: str) -> bool:
        return self.activity.execution_pending(call_id)

    def nested_call_unfinished(self, call_id: str) -> bool:
        return self.activity.nested_call_unfinished(call_id)

    def nested_call_report(self, call_id: str) -> str | None:
        return self.activity.nested_call_report(call_id)

    @property
    def turns(self) -> tuple[Turn, ...]:
        return self._turns.snapshot

    @property
    def open_turn(self) -> Turn | None:
        return self._turns.open_turn

    def current_turn(self) -> Turn:
        turn = self._turns.open_turn
        if turn is None:
            raise SessionStateError("No turn is open")
        return turn

    @property
    def inbox(self) -> Inbox:
        return self._inbox.snapshot

    @property
    def has_wakeup(self) -> bool:
        return self._inbox.has_wakeup

    @property
    def has_step_wakeup(self) -> bool:
        return self._inbox.has_step_wakeup

    @property
    def approvals(self) -> ApprovalState:
        return self._approvals.state

    @property
    def control(self) -> RunControl:
        return self._control

    def approval(self, request_id: str) -> Approval | None:
        return self._approvals.record(request_id)

    def approval_grant(self, tool: str, *, scope: str) -> Approval | None:
        return self._approvals.grant(tool, scope=scope)

    def latest_approval(self, call_id: str) -> Approval | None:
        return self._approvals.latest(call_id)

    async def emit(self, event: RecordedEvent | TransientEvent) -> None:
        match event:
            case RecordedEvent():
                await self.append(event)
            case TransientEvent():
                await self.publish(event)
            case _:
                raise DeclarationError("emit requires a recorded or transient event")

    async def hold_interrupted(self) -> None:
        control = self.control
        if control.stopped:
            await self.repair_interrupted()
            return
        async with self._repair_lock:
            waiting = self.open_turn is not None or self.has_wakeup
            if control.state is ControlState.PAUSING or (waiting and not control.paused):
                await self.append(SessionControlChangedEvent(ControlState.PAUSED))
            await self._close_waits(children=True)
            activity = self.activity
            records = (
                activity.unconfirmed() if activity.resumable else activity.repairs(self.control)
            )
            for record in records:
                await self.append(record)

    async def append(
        self,
        event: RecordedEvent,
        *,
        on_committed: Callable[[], None] | None = None,
        during_run: str | None = None,
        expected_turn: str | None = None,
        expected_input: InboxAddedEvent | None = None,
    ) -> None:
        self.registry.validate(event)
        if self._commits is not None:
            self._commits.check_reentry()
        cancelled = False
        terminal = self._commits is not None or isinstance(
            event,
            ToolExecutionFinishedEvent
            | ToolCallFinishedEvent
            | AssistantMessageEvent
            | StepToolsSelectedEvent
            | ModelRequestFailedEvent
            | SubagentFinishedEvent,
        )
        if terminal:
            checkpoint = asyncio.create_task(
                self._append(
                    event,
                    during_run=during_run,
                    expected_turn=expected_turn,
                    expected_input=expected_input,
                )
            )
            while not checkpoint.done():
                try:
                    await asyncio.shield(checkpoint)
                except asyncio.CancelledError:
                    cancelled = True
            appended = checkpoint.result()
        else:
            appended = await self._append(
                event,
                during_run=during_run,
                expected_turn=expected_turn,
                expected_input=expected_input,
            )
        if on_committed is not None:
            on_committed()
        if cancelled:
            raise asyncio.CancelledError
        try:
            if self.scope is not None:
                for item in appended:
                    await self.scope.dispatch(item)
                    await self.scope.dispatch(item.event)
        finally:
            if isinstance(event, TurnEndedEvent):
                self._release_turn()

    async def publish(self, event: TransientEvent) -> None:
        if not isinstance(event, TransientEvent):
            raise DeclarationError("publish requires a TransientEvent")
        self.registry.validate(event)
        self._observers.notify(event)
        if self.scope is not None:
            await self.scope.dispatch(SessionPublished(self, event))
            await self.scope.dispatch(event)

    async def repair_interrupted(
        self,
        *,
        children: bool = True,
        discard_inbox: bool = False,
        outcome: TurnOutcome | None = None,
    ) -> None:
        async with self._repair_lock:
            await self._repair_interrupted(
                children=children, discard_inbox=discard_inbox, outcome=outcome
            )

    def _check_preconditions(
        self,
        event: RecordedEvent,
        *,
        during_run: str | None,
        expected_turn: str | None,
        expected_input: InboxAddedEvent | None,
    ) -> None:
        if expected_turn is not None:
            turn = self.open_turn
            if turn is None or turn.id != expected_turn:
                raise RunUnavailable("The target turn has already finished")
        if (
            expected_input is not None
            and self._inbox.get(expected_input.message.id) != expected_input
        ):
            raise RunUnavailable("The target input is no longer queued")
        if during_run is not None:
            if not isinstance(event, InboxAddedEvent) or event.mode is not InboxMode.STEER:
                raise RecordError("A run precondition requires steering input")
            turn = self.open_turn
            pending = self._inbox.get(during_run)
            running = turn is not None and turn.start.input_id == during_run
            queued = pending is not None and pending.mode is InboxMode.FOLLOWUP
            if not (running or queued):
                raise SessionStateError("The target run has already finished")

    def _validate_compaction(self, event: CompactionAppliedEvent) -> None:
        through = event.through
        if not self._compacted_through < through <= self._history.next_position or (
            not event.summary.strip()
        ):
            raise RecordError("Compaction must advance a completed context boundary")
        boundaries = {boundary for boundary, _ in self._turn_boundaries}
        boundaries.add(self.imported_history_boundary)
        boundaries.update(step.boundary for step in self._history.completed_steps)
        if event.through not in boundaries:
            raise RecordError("Compaction must end after imported history, a step or a turn")
        if not {*event.preserve_turns, *event.retained_turns} <= self._known_turns:
            raise RecordError("Compaction cannot revive unavailable turns")
        pending_calls: set[str] = set()
        for entry in sorted(self._history.items(), key=lambda entry: entry.position):
            if entry.position >= event.through:
                continue
            if isinstance(entry.message, AssistantMessage):
                pending_calls.update(call.id for call in entry.message.tool_calls)
            elif isinstance(entry.message, ToolMessage):
                pending_calls.discard(entry.message.tool_call_id)
        if pending_calls:
            raise RecordError("Compaction must not split unanswered tool calls")

    async def _repair_interrupted(
        self, *, children: bool, discard_inbox: bool, outcome: TurnOutcome | None
    ) -> None:
        control = self.control
        await self._close_waits(children=children)
        for record in self.activity.repairs(control):
            if isinstance(record, TurnEndedEvent) and outcome is not None:
                record = replace(record, reason=outcome)
            await self.append(record)
        if control.state == ControlState.PAUSING:
            await self.append(SessionControlChangedEvent(ControlState.PAUSED))
        if discard_inbox or (control.stopped and not control.keep_inbox):
            for item in self.inbox.pending:
                await self.append(InboxRemovedEvent(item.message.id, InboxRemovalReason.DISCARDED))
        if control.stopped:
            await self.append(SessionControlChangedEvent(ControlState.ACTIVE))

    async def _close_waits(self, *, children: bool) -> None:
        for child in self.children:
            if children and child.latest.status is SubagentStatus.RUNNING:
                await self.append(
                    SubagentFinishedEvent(
                        child.id,
                        SubagentStatus.INTERRUPTED,
                        "Delegation interrupted; inspect the child log before retrying",
                        run_id=child.latest.call_id,
                    )
                )
        for request_id in self._requests.unfinished():
            await self.append(
                ModelRequestFailedEvent(
                    request_id,
                    ModelRequestOutcome.CANCELLED,
                    "Request interrupted before completion",
                )
            )
        for approval in self.approvals.pending:
            await self.append(
                ApprovalResolvedEvent(approval.request_id, status=ApprovalStatus.INTERRUPTED)
            )


def _opening_state(state: SessionState | None) -> SessionState:
    if state is None:
        return SessionState()
    return renumbered(state)


def _event_registry(scope: Scope | None, registry: EventRegistry | None) -> EventRegistry:
    if registry is not None:
        return registry
    if scope is not None and EventRegistry in scope:
        return scope[EventRegistry]
    return EventRegistry()


def _session_files(files: MemoryFiles | None, state: SessionState) -> MemoryFiles:
    if files is None:
        return MemoryFiles(state.files)
    return files


def _session_assets(assets: MemoryAssets | None, state: SessionState) -> MemoryAssets:
    if assets is None:
        return MemoryAssets(state.assets)
    return assets


def _commit_delivery(
    store: SessionStore | None, timeout_seconds: float | None
) -> CommitDelivery | None:
    if store is None:
        return None
    return CommitDelivery(store.write, timeout_seconds=timeout_seconds)


def _schema(key: str | None, output_schema: Callable[[str], OutputSchema]) -> OutputSchema | None:
    return output_schema(key) if key is not None else None
