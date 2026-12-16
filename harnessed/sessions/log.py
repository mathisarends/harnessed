import asyncio
import hashlib
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import replace
from typing import Self, cast

from harnessed.errors import RunUnavailable, SessionFormatError, SessionStateError
from harnessed.events import Approval as ApprovalEvents
from harnessed.events import (
    ApprovalStatus,
    Compaction,
    ControlState,
    DurableEvent,
    InboxMode,
    InboxRemovalReason,
    IncludedObservation,
    Model,
    ModelRequestOutcome,
    Observation,
    Session,
    Subagent,
    SubagentStatus,
    Tool,
    TransientEvent,
    TurnOutcome,
)
from harnessed.events import Inbox as InboxEvents
from harnessed.events import Message as MessageEvents
from harnessed.events import Turn as TurnEvents
from harnessed.events.registry import EventRegistry
from harnessed.kernel import Scope
from harnessed.models import (
    AssistantMessage,
    Message,
    ModelRequest,
    ModelUsage,
    ToolMessage,
    UserMessage,
)
from harnessed.models.assets import AssetStore, MemoryAssets
from harnessed.models.messages import SpillRef
from harnessed.models.model import sum_usage
from harnessed.models.values import JSONValue
from harnessed.sessions.projections.approvals import Approval, ApprovalProjection, ApprovalState
from harnessed.sessions.projections.children import ChildProjection, ChildSession
from harnessed.sessions.projections.control import RunControl
from harnessed.sessions.projections.inbox import Inbox, InboxProjection
from harnessed.sessions.projections.requests import RequestProjection
from harnessed.sessions.projections.turns import Turn, TurnProjection, recorded_usage

from .budgets import TokenLedger
from .checkpoint import SessionCheckpoint, StepSpan, TurnSpan
from .commit import CommitCapture, CommitDelivery, SessionCommit
from .files import MemoryFiles
from .history import WorkingHistory
from .history import derive_messages as derive_messages
from .history import derive_requests as derive_requests
from .hooks import SessionAppended, SessionPublished
from .images import SessionImages
from .observers import LogObservers
from .recorder import SessionRecorder, images
from .reopening import OpenTurn
from .repair import InterruptedActivity
from .state import (
    HistoryEntry,
    HistoryStep,
    HistoryTurn,
    SessionState,
    image_refs,
    validate_conversation_message_id,
)
from .store import SessionStore, StoredConversation


class SessionLog:
    """Own live conversation state and the current turn's execution events."""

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
        if registry is None:
            registry = (
                scope[EventRegistry]
                if scope is not None and EventRegistry in scope
                else EventRegistry()
            )
        self.registry = registry
        self.id = session_id
        self.scope = scope
        self._events: list[DurableEvent] = []
        self._snapshot: tuple[DurableEvent, ...] | None = None
        self._last: dict[type[DurableEvent], tuple[int, DurableEvent]] = {}
        self._files = files if files is not None else MemoryFiles(state.files if state else ())
        self._assets = assets if assets is not None else MemoryAssets(state.assets if state else ())
        self._images = SessionImages(self._assets)
        self._observers = LogObservers()
        self._lock = asyncio.Lock()
        self._repair_lock = asyncio.Lock()
        self._inbox = InboxProjection()
        self.budget = TokenLedger(None)
        self._notification_budgets: dict[str, TokenLedger] = {}
        self._approvals = ApprovalProjection()
        self._control = RunControl(())
        self._requests = RequestProjection()
        self._turns = TurnProjection()
        self._children = ChildProjection(
            state.children if state else (), state.parent if state else None
        )
        self._turn_boundaries = [(turn.boundary, turn.id) for turn in state.turns] if state else []
        self._known_turns = {turn.id for turn in state.turns} if state else set()
        self._user_instructions = list(state.user_instructions) if state is not None else []
        self._history = WorkingHistory(state)
        self._sequence = state.next_sequence if state else 0
        self._compacted_through = state.compacted_through if state else 0
        self._preserved_turns = state.preserved_turns if state else ()
        self._uncompacted_turns = state.turns_since_compaction if state else 0
        self._closed_count = len(self._turn_boundaries)
        self.store = store
        self._commits = (
            CommitDelivery(store.write, timeout_seconds=commit_timeout_seconds)
            if store is not None
            else None
        )
        # Only a session with a store keeps track of what it has not written yet.
        self._recorder: SessionRecorder | None = None
        if store is not None:
            self._record(state)
        self._replayed = 0
        self._idle_state: SessionState | None = None
        self._turn_input: InboxEvents.AddedEvent | None = None

    @property
    def persistent(self) -> bool:
        return self._commits is not None

    @property
    def persistence_failed(self) -> bool:
        return self._commits is not None and self._commits.failed

    def check_persistence(self) -> None:
        """Raise the stored delivery error before acknowledging a projected change."""
        if self._commits is not None:
            self._commits.check()

    @property
    def commit_timeout_seconds(self) -> float | None:
        """The deadline for each commit delivery, if any."""
        return self._commits.timeout_seconds if self._commits is not None else None

    async def flush(self) -> None:
        """Deliver pending changes, draining a delivery even if the waiter is cancelled."""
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

    async def close_persistence(self) -> None:
        """Deliver remaining changes and commit later teardown changes immediately."""
        if self._commits is not None:
            self._commits.close()
            if not self._commits.failed:
                await self.flush()

    @classmethod
    def recording(
        cls, session_id: str, *, state: SessionState, assets: MemoryAssets, files: MemoryFiles
    ) -> Self:
        """A detached log that collects what a store would write, for a conversion."""
        log = cls(session_id, state=state, assets=assets, files=files)
        log._record(state)
        return log

    def replay(self, events: Iterable[DurableEvent], *, position: int) -> None:
        """Project events recorded elsewhere and continue at ``position``."""
        for event in events:
            self._sequence = position
            self._project(event, position, self._approvals.transition(event))
        self._sequence = position

    def pending_commit(self) -> SessionCommit:
        """Everything not yet written, as one commit."""
        capture = self._capture()
        return SessionCommit(self.id, capture.messages, capture.checkpoint)

    def _record(self, state: SessionState | None) -> None:
        self._recorder = SessionRecorder(self._assets, self._files)
        if state is not None:
            self._recorder.imported_instructions = state.user_instructions
            for entry in self._history.take_added():
                self._recorder.add(entry)

    def restore(self, conversation: StoredConversation) -> None:
        """Continue a stored session in this fresh log without dispatching hooks."""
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
        self._sequence = checkpoint.next_position
        self._control = RunControl(
            (Session.ControlChangedEvent(checkpoint.control, checkpoint.keep_inbox),)
        )
        for item in checkpoint.inbox:
            self._inbox.apply(item)
        for approval in checkpoint.approvals:
            self._approvals.apply(approval)
        if checkpoint.turn is not None:
            self._known_turns.add(checkpoint.turn.start.turn_id)
            self._turn_input = self._inbox.get(checkpoint.turn.start.input_id or "")
            turn = OpenTurn(checkpoint.turn, conversation.stored, conversation.context)
            self._reopen(tuple(turn.events()), requests=checkpoint.turn.model_requests)
        if self._recorder is not None:
            self._recorder.restore(checkpoint, conversation.stored)
            for message in conversation.added:
                self._recorder.add(message)
        self._check_files()
        self._retain_resources()

    def _reopen(self, events: tuple[DurableEvent, ...], *, requests: int) -> None:
        """Show the open turn to the projections that read a turn through its events."""
        for offset, event in enumerate(events, start=self._sequence - len(events)):
            self._events.append(event)
            self._last[type(event)] = (offset, event)
            self._turns.apply(event)
            self._requests.apply(event)
        self._requests.model_request_count = requests
        self._replayed = len(events)
        self._snapshot = None

    def checkpoint(self) -> SessionCheckpoint:
        """The session's current state besides its messages."""
        recorder = self._recorder
        if recorder is None:
            raise SessionStateError("Only a session with a store has a checkpoint")
        images = recorder.unstored_images(item.message.content for item in self._inbox.pending)
        return SessionCheckpoint(
            self.id,
            next_position=self._sequence,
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
            inbox=self._inbox.pending,
            approvals=tuple(a for a in self.approvals.records if a.is_grant or a.pending),
            children=self.children,
            parent=self.parent,
            turn=recorder.turn.capture(),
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
    def next_sequence(self) -> int:
        return self._sequence

    @property
    def compacted_through(self) -> int:
        return self._compacted_through

    def _capture(self) -> CommitCapture:
        assert self._recorder is not None
        return CommitCapture(self._recorder.pending, self.checkpoint())

    async def _deliver(self) -> None:
        async with self._lock:
            await self._hand_over()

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
        self._idle_state = None
        self._images.clear()
        self._assets.clear()
        self._files.clear()

    @property
    def assets(self) -> AssetStore:
        """The asset backend paired with this log; ownership cannot be replaced."""
        return self._assets

    async def resolve_request(self, request: ModelRequest) -> ModelRequest:
        """Resolve stored images for manual model replay without changing the log.

        Only images in this request are read. Missing or corrupt assets fail
        explicitly. The returned transport copy can hold large image payloads;
        callers should release it after use.
        """
        return await self._images.resolve(request)

    async def retain_message[M: Message](self, message: M) -> M:
        """Move inline image payloads of a new message into this log's assets."""
        return await self._images.retain_message(message)

    async def retain_request(self, request: ModelRequest) -> ModelRequest:
        """Move inline image payloads of a model request into this log's assets."""
        return await self._images.retain_request(request)

    @property
    def completed_steps(self) -> tuple[HistoryStep, ...]:
        """Closed steps of the working history, oldest first."""
        return tuple(self._history.completed_steps)

    @property
    def imported_history_boundary(self) -> int:
        """First position after the initial imported messages, or zero without them."""
        return self._history.imported_boundary

    def review_instructions(self) -> tuple[str, ...]:
        """Original admitted user text, including steering already addressed to this turn."""
        pending = self.inbox.next_step
        return (
            *self._user_instructions,
            *(item.user_instruction for item in pending if item.user_instruction is not None),
        )

    def history_entries(self) -> tuple[HistoryEntry, ...]:
        """Entries of the working history in conversation order."""
        return self._history.items()

    @property
    def events(self) -> tuple[DurableEvent, ...]:
        """The open turn's events; a reopened session lists only those since it opened."""
        if self._snapshot is None:
            self._snapshot = tuple(self._events[self._replayed :])
        return self._snapshot

    @property
    def closed_turn_count(self) -> int:
        return self._closed_count

    @property
    def plugin_values(self) -> dict[str, JSONValue]:
        """Committed plugin values by key; each value is frozen JSON."""
        return self._history.plugin_values.copy()

    @property
    def resources(self) -> tuple[SpillRef, ...]:
        return tuple(
            dict.fromkeys(ref for entry in self._history.items() for ref in entry.resources)
        )

    def fork_conversation(self, call_id: str) -> SessionState:
        """Capture the retained conversation before the batch containing this delegation."""
        history = self._history.fork_entries(call_id)
        keys = {ref.path for entry in history for ref in entry.resources}
        return SessionState(
            history=history,
            assets=self._assets.snapshot(image_refs(history)),
            files=self._files.snapshot(keys),
        )

    def state(self) -> SessionState:
        """The conversation so far, without queued input or unfinished tool calls."""
        turn = self.open_turn
        entries = self._history.settled()
        keys = {ref.path for entry in entries for ref in entry.resources}
        assets = self._assets.snapshot(image_refs(entries))
        files = self._files.snapshot(keys)
        # Plugins can update stored files independently of a log append.
        cached = self._idle_state
        if cached is not None and cached.files == files and cached.assets == assets:
            return cached
        turns = [HistoryTurn(turn_id, boundary) for boundary, turn_id in self._turn_boundaries]
        if turn is not None:
            recorded = [entry.position for entry in entries if entry.turn_id == turn.id]
            if recorded:
                turns.append(HistoryTurn(turn.id, max(recorded) + 1))
        known = {item.id for item in turns}
        self._idle_state = SessionState(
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
        return self._idle_state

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
    def parent(self) -> Subagent.LinkedEvent | None:
        return self._children.parent

    @property
    def tree_usage(self) -> ModelUsage:
        """Local usage plus recorded child receipts, including their descendants."""
        return sum_usage(
            (self.usage, *(run.usage for child in self.children for run in child.runs))
        )

    @property
    def active_budget(self) -> TokenLedger | None:
        """Manual compaction between turns never spends the previous turn's allowance."""
        if self.open_turn is None or self.budget.snapshot is None:
            return None
        return self.budget

    def bind_notification(self, message_id: str, budget: TokenLedger) -> None:
        """An idle wakeup continues the budget of the run that spawned the child."""
        self._notification_budgets[message_id] = budget

    def notification_budget(self, message_id: str | None) -> TokenLedger | None:
        return self._notification_budgets.get(message_id) if message_id is not None else None

    def _release_turn(self) -> None:
        """Release execution buffers after publishing the terminal result."""
        self._events.clear()
        self._replayed = 0
        self._snapshot = None
        self._turns.release_closed()
        self._requests.release_turn()
        self._approvals.release_turn()
        self._retain_resources()

    def _retain_resources(self) -> None:
        entries = self._history.items()
        refs = image_refs(entries)
        refs |= images(event.message.content for event in self._inbox.pending)
        if self._recorder is not None:
            refs |= images(self._recorder.turn.content())
        self._assets.retain(refs)
        paths = {ref.path for entry in entries for ref in entry.resources}
        self._files.retain(paths)
        self._images.clear()

    def subscribe(
        self, *, transient: bool = False, buffer_size: int = 256
    ) -> AsyncIterator[DurableEvent | TransientEvent]:
        """Observe acknowledged records; optionally include live notifications."""
        return self._observers.subscribe(transient=transient, buffer_size=buffer_size)

    def __len__(self) -> int:
        return self._sequence

    def finish_subscriptions(self) -> None:
        """Finish audit subscriptions after dependent plugins have torn down."""
        self._observers.finish()

    @property
    def uncompacted_turn_count(self) -> int:
        return self._uncompacted_turns

    def last[E: DurableEvent](self, kind: type[E]) -> E | None:
        """Return the last event of an exact registered kind in constant time."""
        indexed = self._last.get(kind)
        return cast(E, indexed[1]) if indexed is not None else None

    def since[E: DurableEvent](self, kind: type[E]) -> tuple[DurableEvent, ...]:
        """Return the suffix after the last event of this exact kind."""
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
        """Look up the final submitted request by its identity within the current turn."""
        return self._requests.request(request_id)

    def included_observations(self, request: ModelRequest) -> tuple[IncludedObservation, ...]:
        """Return provenance of observation messages retained in this request."""
        return self._history.included_observations(request.messages)

    def request_finished(self, request_id: str) -> bool:
        """Whether a reply or failure has closed this current-turn request."""
        return self._requests.finished(request_id)

    def execution_pending(self, call_id: str) -> bool:
        """Whether a tool execution start is still missing its receipt."""
        return self._requests.execution_pending(call_id)

    @property
    def turns(self) -> tuple[Turn, ...]:
        return self._turns.snapshot

    @property
    def open_turn(self) -> Turn | None:
        return self._turns.open_turn

    def current_turn(self) -> Turn:
        """Return the open turn that runtime steps require."""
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

    async def append(
        self,
        event: DurableEvent,
        *,
        on_committed: Callable[[], None] | None = None,
        during_run: str | None = None,
        expected_turn: str | None = None,
        expected_input: InboxEvents.AddedEvent | None = None,
    ) -> None:
        """Admit an event and commit it before notifying observers.

        Expected turn/input conditions are checked under the admission lock;
        a stale target raises RunUnavailable without recording the event.
        """
        self.registry.validate(event)
        if self._commits is not None:
            self._commits.check_reentry()
        cancelled = False
        terminal = self._commits is not None or isinstance(
            event,
            Tool.ExecutionFinishedEvent
            | Tool.CallFinishedEvent
            | MessageEvents.AssistantEvent
            | Model.RequestFailedEvent
            | Subagent.FinishedEvent,
        )
        if terminal:
            # An invocation/review already finished. Drain its checkpoint even if
            # abort arrives while another append owns the log lock. Observers stay
            # outside this shield so an unresponsive hook cannot block cancellation.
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
            # A successful commit transfers ownership even if its caller disconnected.
            on_committed()
        if cancelled:
            raise asyncio.CancelledError
        try:
            if self.scope is not None:
                for item in appended:
                    await self.scope.dispatch(item)
                    await self.scope.dispatch(item.event)
        finally:
            if isinstance(event, TurnEvents.EndedEvent):
                self._release_turn()

    async def _append(
        self,
        event: DurableEvent,
        *,
        during_run: str | None = None,
        expected_turn: str | None = None,
        expected_input: InboxEvents.AddedEvent | None = None,
    ) -> tuple[SessionAppended, ...]:
        async with self._lock:
            self.registry.validate(event)
            self.check_persistence()
            if isinstance(
                event,
                InboxEvents.AddedEvent
                | MessageEvents.AppendedEvent
                | MessageEvents.UserEvent
                | Observation.RecordedEvent,
            ):
                validate_conversation_message_id(event.message.id)
            # Additive input must not claim an acknowledged run's queued message.
            # Check under the admission lock, before retaining images or recording state.
            if (
                isinstance(event, MessageEvents.AppendedEvent)
                and isinstance(event.message, UserMessage)
                and self._inbox.queued(event.message.id)
            ):
                raise ValueError(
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
            if isinstance(event, TurnEvents.EndedEvent):
                turn = self.current_turn()
                event = replace(event, usage=recorded_usage(turn.events))
                rejected_input = self._reject_turn_input(turn.start.input_id, event.reason)
            seq = self._sequence
            if isinstance(event, TurnEvents.StartedEvent):
                self._turn_input = self._inbox.get(event.input_id or "")
            if isinstance(event, Compaction.AppliedEvent):
                self._validate_compaction(event, seq)
            self._project(event, seq, approval)
            self.registry.validate(event)
            item = SessionAppended(self, event, seq)
            appended = (item,) if rejected_input is None else (rejected_input, item)
            await self._deliver_appended(appended)
            return appended

    def _reject_turn_input(
        self, input_id: str | None, outcome: TurnOutcome
    ) -> SessionAppended | None:
        if input_id is None:
            return None
        if outcome not in (TurnOutcome.REJECTED, TurnOutcome.TIMEOUT):
            return None
        pending = self._inbox.get(input_id)
        # A later input can reuse the ID of the one that started this turn.
        if pending is None or pending is not self._turn_input:
            return None
        removed = InboxEvents.RemovedEvent(input_id, InboxRemovalReason.REJECTED)
        self.registry.validate(removed)
        seq = self._sequence
        self._project(removed, seq, None)
        return SessionAppended(self, removed, seq)

    async def _deliver_appended(self, appended: tuple[SessionAppended, ...]) -> None:
        if self._commits is not None:
            barrier = False
            for item in appended:
                if self._commits.record(item.event):
                    barrier = True
            if barrier:
                # A rejected input and its turn end share one commit.
                await self._hand_over()
        for item in appended:
            self._observers.notify(item.event)

    async def publish(self, event: TransientEvent) -> None:
        """Deliver a live event without persistence or projection changes."""
        if not isinstance(event, TransientEvent):
            raise TypeError("publish requires a TransientEvent")
        self.registry.validate(event)
        self._observers.notify(event)
        if self.scope is not None:
            await self.scope.dispatch(SessionPublished(self, event))
            await self.scope.dispatch(event)

    async def emit(self, event: DurableEvent | TransientEvent) -> None:
        """Admit an execution record or publish a live notification through the same catalog."""
        if isinstance(event, DurableEvent):
            await self.append(event)
        elif isinstance(event, TransientEvent):
            await self.publish(event)
        else:
            raise TypeError("emit requires a durable or transient event")

    async def repair_interrupted(
        self,
        *,
        children: bool = True,
        discard_inbox: bool = False,
        outcome: TurnOutcome | None = None,
    ) -> None:
        """Close unfinished activity and answer tool calls after cancellation or resume.

        discard_inbox also discards every queued input, as after a driver failure.
        """
        async with self._repair_lock:
            await self._repair_interrupted(
                children=children, discard_inbox=discard_inbox, outcome=outcome
            )

    async def hold_interrupted(self) -> None:
        """Pause a reopened session that still has work, so only ``resume()`` continues it.

        A step with a recorded answer stays open, and resuming settles its tool
        calls. A step without one is closed as interrupted, and resuming asks the
        model again. A stop or abort that was already requested is completed.
        """
        control = self.control
        if control.stopped:
            await self.repair_interrupted()
            return
        async with self._repair_lock:
            waiting = self.open_turn is not None or self.has_wakeup
            if control.state is ControlState.PAUSING or (waiting and not control.paused):
                await self.append(Session.ControlChangedEvent(ControlState.PAUSED))
            await self._close_waits(children=True)
            activity = InterruptedActivity.scan(self._events)
            records = (
                activity.unconfirmed() if activity.resumable else activity.repairs(self.control)
            )
            for record in records:
                await self.append(record)

    def _check_preconditions(
        self,
        event: DurableEvent,
        *,
        during_run: str | None,
        expected_turn: str | None,
        expected_input: InboxEvents.AddedEvent | None,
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
            if not isinstance(event, InboxEvents.AddedEvent) or event.mode is not InboxMode.STEER:
                raise ValueError("A run precondition requires steering input")
            turn = self.open_turn
            pending = self._inbox.get(during_run)
            if not (
                (turn is not None and turn.start.input_id == during_run)
                or (pending is not None and pending.mode is InboxMode.FOLLOWUP)
            ):
                raise SessionStateError("The target run has already finished")

    def _validate_compaction(self, event: Compaction.AppliedEvent, seq: int) -> None:
        if not self._compacted_through < event.through <= seq or not event.summary.strip():
            raise ValueError("Compaction must advance a completed context boundary")
        boundaries = {boundary for boundary, _ in self._turn_boundaries}
        boundaries.add(self.imported_history_boundary)
        boundaries.update(step.boundary for step in self._history.completed_steps)
        if event.through not in boundaries:
            raise ValueError("Compaction must end after imported history, a step or a turn")
        if not {*event.preserve_turns, *event.retained_turns} <= self._known_turns:
            raise ValueError("Compaction cannot revive unavailable turns")
        pending_calls: set[str] = set()
        for entry in sorted(self._history.items(), key=lambda entry: entry.position):
            if entry.position >= event.through:
                continue
            if isinstance(entry.message, AssistantMessage):
                pending_calls.update(call.id for call in entry.message.tool_calls)
            elif isinstance(entry.message, ToolMessage):
                pending_calls.discard(entry.message.tool_call_id)
        if pending_calls:
            raise ValueError("Compaction must not split unanswered tool calls")

    def _project(self, event: DurableEvent, seq: int, approval: Approval | None) -> None:
        # The conversation state holds neither controls nor queued input.
        if not isinstance(
            event, Session.ControlChangedEvent | InboxEvents.AddedEvent | InboxEvents.RemovedEvent
        ):
            self._idle_state = None
        self._sequence += 1
        self._events.append(event)
        self._last[type(event)] = (seq, event)
        self._snapshot = None
        self._turns.apply(event)
        self._children.apply(event)
        if isinstance(event, InboxEvents.RemovedEvent):
            self._notification_budgets.pop(event.message_id, None)
        if isinstance(event, TurnEvents.StartedEvent):
            self._known_turns.add(event.turn_id)
        elif isinstance(event, TurnEvents.EndedEvent):
            self._turn_input = None
            self._turn_boundaries.append((seq + 1, event.turn_id))
            self._closed_count += 1
            self._uncompacted_turns += 1
        instruction = None
        if isinstance(event, MessageEvents.UserEvent):
            self._notification_budgets.pop(event.message.id, None)
            original = self._inbox.get(event.message.id)
            instruction = original.user_instruction if original is not None else None
            if instruction is not None:
                self._user_instructions.append(instruction)
        self._history.apply(event, seq)
        added = self._history.take_added()
        if self._recorder is not None:
            self._recorder.turn.observe(event, seq)
            for entry in added:
                self._recorder.add(entry, instruction=instruction)
        if isinstance(event, Compaction.AppliedEvent):
            self._apply_compaction(event)
        self._requests.apply(event)
        self._inbox.apply(event)
        if approval is not None:
            self._approvals.apply(approval)
        if isinstance(event, Session.ControlChangedEvent):
            self._control = RunControl((event,))

    def _apply_compaction(self, event: Compaction.AppliedEvent) -> None:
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
            if kind in (Compaction.AppliedEvent, Session.ControlChangedEvent)
        }
        self._retain_resources()

    async def _repair_interrupted(
        self, *, children: bool, discard_inbox: bool, outcome: TurnOutcome | None
    ) -> None:
        control = self.control
        await self._close_waits(children=children)
        for record in InterruptedActivity.scan(self._events).repairs(control):
            if isinstance(record, TurnEvents.EndedEvent) and outcome is not None:
                record = replace(record, reason=outcome)
            await self.append(record)
        if control.state == ControlState.PAUSING:
            await self.append(Session.ControlChangedEvent(ControlState.PAUSED))
        if discard_inbox or (control.stopped and not control.keep_inbox):
            for item in self.inbox.pending:
                await self.append(
                    InboxEvents.RemovedEvent(item.message.id, InboxRemovalReason.DISCARDED)
                )
        if control.stopped:
            await self.append(Session.ControlChangedEvent(ControlState.ACTIVE))

    async def _close_waits(self, *, children: bool) -> None:
        """Close the children, model requests and approvals that nobody waits for anymore."""
        for child in self.children:
            if children and child.latest.status is SubagentStatus.RUNNING:
                await self.append(
                    Subagent.FinishedEvent(
                        child.id,
                        SubagentStatus.INTERRUPTED,
                        "Delegation interrupted; inspect the child log before retrying",
                        run_id=child.latest.call_id,
                    )
                )
        for request_id in self._requests.unfinished():
            await self.append(
                Model.RequestFailedEvent(
                    request_id,
                    ModelRequestOutcome.CANCELLED,
                    "Request interrupted before completion",
                )
            )
        for approval in self.approvals.pending:
            await self.append(
                ApprovalEvents.ResolvedEvent(approval.request_id, status=ApprovalStatus.INTERRUPTED)
            )
