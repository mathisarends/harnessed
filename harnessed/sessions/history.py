from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from typing import TypedDict, Unpack

from harnessed.errors import SessionStateError
from harnessed.events import (
    Compaction,
    DurableEvent,
    IncludedObservation,
    MessageLifetime,
    Model,
    Observation,
    Plugin,
    Spill,
    Step,
    StepOutcome,
    Tool,
    Turn,
)
from harnessed.events import Message as MessageEvents
from harnessed.models import AssistantMessage, Message, ModelRequest, SystemMessage, ToolMessage
from harnessed.models.messages import SpillRef
from harnessed.models.values import JSONValue

from .state import HistoryEntry, HistoryStep, SessionState
from .store import StoredConversation


class WorkingHistory:
    """Retained conversation values, independent of execution-event storage."""

    def __init__(self, state: SessionState | None = None) -> None:
        self._items: dict[int, HistoryEntry] = (
            {entry.position: entry for entry in state.history} if state is not None else {}
        )
        self.plugin_values: dict[str, JSONValue] = (
            dict(state.plugin_values) if state is not None else {}
        )
        self._snapshot: tuple[Message, ...] | None = None
        self._turn: str | None = None
        self._step_start = 0
        self.completed_steps = list(state.steps) if state is not None else []
        self.max_observations = state.observation_limit if state is not None else None
        self._expired: dict[str, set[int]] = {}
        self._added = list(self._items.values())

    def restore(self, conversation: StoredConversation) -> None:
        """Continue a stored conversation; its messages are not new ones."""
        checkpoint = conversation.checkpoint
        self._items = {entry.position: entry for entry in conversation.context}
        self._added.clear()
        self._snapshot = None
        self.plugin_values = dict(checkpoint.plugin_values)
        self.completed_steps = [
            HistoryStep(turn.id, step.start, step.boundary)
            for turn in checkpoint.turns
            for step in turn.steps
        ]
        self.max_observations = checkpoint.observation_limit
        self._expired = {
            path: {
                message.position
                for message in conversation.stored
                if any(ref.path == path for ref in message.resources)
            }
            for path in checkpoint.expired_files
        }
        if checkpoint.turn is not None:
            self._turn = checkpoint.turn.start.turn_id
            latest = checkpoint.turn.latest
            self._step_start = latest.start if latest is not None else 0

    @property
    def expired(self) -> tuple[str, ...]:
        """Files that a stored message still names although they are gone."""
        return tuple(sorted(self._expired))

    def retained_before(self, boundary: int) -> tuple[int, ...]:
        """Positions compaction kept although they lie before its boundary."""
        kept = [
            position
            for position, entry in self._items.items()
            if position < boundary and entry.message.id != "system"
        ]
        kept.sort()
        return tuple(kept)

    def settled(self) -> tuple[HistoryEntry, ...]:
        """Session messages up to the first tool batch that still lacks a result."""
        entries = [
            entry
            for entry in self.items()
            if entry.message.id != "system" and entry.lifetime is MessageLifetime.SESSION
        ]
        unanswered: dict[str, int] = {}
        for index, entry in enumerate(entries):
            if isinstance(entry.message, AssistantMessage):
                unanswered.update((call.id, index) for call in entry.message.tool_calls)
            elif isinstance(entry.message, ToolMessage):
                unanswered.pop(entry.message.tool_call_id, None)
        return tuple(entries[: min(unanswered.values(), default=len(entries))])

    def take_added(self) -> tuple[HistoryEntry, ...]:
        """Conversation messages recorded since the last call, in order."""
        added = tuple(entry for entry in self._added if entry.message.id != "system")
        self._added.clear()
        return added

    def apply(self, event: DurableEvent, seq: int) -> None:
        self._snapshot = None
        if isinstance(event, _BOUNDARY_EVENTS):
            self._apply_boundary(event, seq)
        elif isinstance(event, _MESSAGE_EVENTS):
            self._apply_message(event, seq)
        else:
            self._apply_context(event, seq)

    def items(self) -> tuple[HistoryEntry, ...]:
        def position(item: HistoryEntry) -> int:
            if item.message.id == "system":
                return -2
            if item.message.id.startswith("compaction:"):
                return -1
            return item.position

        return tuple(sorted(self._items.values(), key=position))

    def fork_entries(self, call_id: str) -> tuple[HistoryEntry, ...]:
        """Import only complete conversation batches into the child's fresh history."""
        items = self.items()
        batch = next(
            (
                entry.position
                for entry in reversed(items)
                if isinstance(entry.message, AssistantMessage)
                and any(call.id == call_id for call in entry.message.tool_calls)
            ),
            None,
        )
        if batch is None:
            raise SessionStateError("A conversation fork requires a recorded tool batch")
        retained: list[HistoryEntry] = []
        for entry in items:
            message = entry.message
            if (
                entry.position >= batch
                or (isinstance(message, SystemMessage) and not message.id.startswith("compaction:"))
                or message.id.startswith("mount-context:")
            ):
                continue
            if isinstance(message, AssistantMessage):
                # Signed replay data and reasoning belong to the originating model.
                message = replace(message, provider_state=None, reasoning="")
            elif isinstance(message, ToolMessage):
                message = replace(message, revealed_tools=())
            retained.append(HistoryEntry(len(retained), message, resources=entry.resources))
        return tuple(retained)

    def snapshot(self) -> tuple[Message, ...]:
        if self._snapshot is None:
            self._snapshot = tuple(item.message for item in self.items())
        return self._snapshot

    def entries(self) -> tuple[tuple[int, Message], ...]:
        return tuple((item.position, item.message) for item in self.items())

    @property
    def imported_boundary(self) -> int:
        """End of the initial history seeded without runtime input or step metadata."""
        # from_messages() allocates consecutive positions starting at zero. Live
        # inputs, observations and tool results carry their own provenance.
        for position in range(len(self._items)):
            entry = self._items.get(position)
            if (
                entry is None
                or entry.turn_id is not None
                or entry.is_input
                or entry.observation is not None
                or (
                    isinstance(entry.message, SystemMessage)
                    and not entry.message.id.startswith("compaction:")
                )
            ):
                return position
        return len(self._items)

    def origin(self, seq: int) -> str | None:
        item = self._items.get(seq)
        return item.turn_id if item is not None else None

    def included_observations(
        self, messages: tuple[Message, ...]
    ) -> tuple[IncludedObservation, ...]:
        observations = [item for item in self.items() if item.observation is not None]
        if not observations:
            return ()
        selected = {
            entry.position
            for message, entry in match_history(messages, observations)
            if entry is not None and message == entry.message
        }
        return tuple(
            item.observation
            for item in observations
            if item.observation is not None and item.position in selected
        )

    def _apply_boundary(self, event: DurableEvent, seq: int) -> None:
        match event:
            case Turn.StartedEvent():
                self._turn = event.turn_id
            case Step.StartedEvent():
                self._step_start = seq
            case Step.EndedEvent():
                if event.reason is StepOutcome.COMPLETED:
                    self.completed_steps.append(
                        HistoryStep(event.turn_id, self._step_start, seq + 1)
                    )
            case Turn.EndedEvent():
                self._items = {
                    pos: item
                    for pos, item in self._items.items()
                    if item.lifetime != MessageLifetime.TURN
                }
                self._turn = None
            case Compaction.AppliedEvent():
                self._items = {item.position: item for item in self._compacted(event, seq)}
                self._expired = {
                    path: kept
                    for path, positions in self._expired.items()
                    if (kept := positions & self._items.keys())
                }
                self.completed_steps = [
                    step for step in self.completed_steps if step.boundary > event.through
                ]

    def _apply_message(self, event: DurableEvent, seq: int) -> None:
        match event:
            case MessageEvents.SystemEvent():
                self._items = {
                    pos: item for pos, item in self._items.items() if item.message.id != "system"
                }
                if event.content:
                    self._put(seq, SystemMessage(event.content, id="system"))
            case MessageEvents.UserEvent() | MessageEvents.AssistantEvent():
                self._put(seq, event.message, is_input=isinstance(event, MessageEvents.UserEvent))
            case Tool.CallFinishedEvent():
                self._put(
                    seq,
                    ToolMessage(
                        event.result.content,
                        tool_call_id=event.call_id,
                        id=event.call_id,
                        status=event.result.status,
                        exit_code=event.result.exit_code,
                        revealed_tools=event.result.revealed_tools,
                    ),
                    resources=(event.result.spill,) if event.result.spill is not None else (),
                )
            case MessageEvents.AppendedEvent():
                self._put(seq, event.message, lifetime=event.lifetime, is_input=True)

    def _apply_context(self, event: DurableEvent, seq: int) -> None:
        match event:
            case Plugin.ValueChangedEvent():
                self.plugin_values[event.key] = event.value
            case Observation.RecordedEvent():
                if event.message.content:
                    self._put(
                        seq,
                        event.message,
                        observation=IncludedObservation(
                            event.source,
                            event.refs,
                            turn_id=event.turn_id,
                            step=event.step,
                            message_id=event.message.id,
                        ),
                    )
                self._limit_observations()
            case Observation.PolicyAppliedEvent():
                self.max_observations = event.max_observations
                self._limit_observations()
            case Spill.ExpiredEvent():
                self._expired[event.ref.path] = {
                    pos for pos, item in self._items.items() if event.ref in item.resources
                }
                self._items = {
                    pos: replace(
                        item,
                        resources=tuple(
                            ref for ref in item.resources if ref.path != event.ref.path
                        ),
                    )
                    for pos, item in self._items.items()
                }

    def _compacted(self, applied: Compaction.AppliedEvent, seq: int) -> tuple[HistoryEntry, ...]:
        preserved = (*applied.preserve_turns, *applied.retained_turns)
        kept = [
            item
            for item in self.items()
            if (
                item.position >= applied.through
                or item.message.id == "system"
                or item.turn_id in preserved
                or item.position in applied.preserve_inputs
            )
            and not item.message.id.startswith("compaction:")
        ]
        resources = tuple(dict.fromkeys(ref for item in self.items() for ref in item.resources))
        summary = HistoryEntry(
            seq,
            SystemMessage(
                f"Conversation summary:\n{applied.summary}",
                id=f"compaction:{applied.id or seq}",
            ),
            resources=resources,
        )
        self._added.append(summary)
        return (*kept, summary)

    def _put(self, seq: int, message: Message, **metadata: Unpack[_EntryMetadata]) -> None:
        entry = HistoryEntry(seq, message, self._turn, **metadata)
        for ref in entry.resources:
            # The same output was produced again, so its text is available again.
            self._expired.pop(ref.path, None)
        self._items[seq] = entry
        self._added.append(entry)

    def _limit_observations(self) -> None:
        if self.max_observations is None:
            return
        seen: dict[str, int] = {}
        for pos, item in reversed(tuple(self._items.items())):
            if item.observation is None:
                continue
            source = item.observation.source
            seen[source] = seen.get(source, 0) + 1
            if seen[source] > self.max_observations:
                del self._items[pos]


_BOUNDARY_EVENTS = (
    Turn.StartedEvent,
    Step.StartedEvent,
    Step.EndedEvent,
    Turn.EndedEvent,
    Compaction.AppliedEvent,
)


_MESSAGE_EVENTS = (
    MessageEvents.SystemEvent,
    MessageEvents.UserEvent,
    MessageEvents.AssistantEvent,
    Tool.CallFinishedEvent,
    MessageEvents.AppendedEvent,
)


class _EntryMetadata(TypedDict, total=False):
    lifetime: MessageLifetime
    observation: IncludedObservation
    resources: tuple[SpillRef, ...]
    is_input: bool


def match_history(
    messages: tuple[Message, ...], entries: Sequence[HistoryEntry]
) -> Iterable[tuple[Message, HistoryEntry | None]]:
    """Match each request message to at most one recorded occurrence.

    Hooks can drop, reorder or edit messages. For a reused ID prefer the
    original object, then the newest remaining occurrence of that ID.
    """
    if len(messages) == len(entries) and all(
        message is entry.message for message, entry in zip(messages, entries, strict=True)
    ):
        return zip(messages, entries, strict=True)
    available: dict[str, list[HistoryEntry]] = {}
    for entry in entries:
        available.setdefault(entry.message.id, []).append(entry)
    matches: list[tuple[Message, HistoryEntry | None]] = []
    for message in reversed(messages):
        candidates = available.get(message.id)
        if not candidates:
            matches.append((message, None))
            continue
        index = -1
        if len(candidates) > 1 and candidates[-1].message is not message:
            index = next((i for i, item in enumerate(candidates) if item.message is message), -1)
        matches.append((message, candidates.pop(index)))
    matches.reverse()
    return matches


def derive_requests(events: Iterable[DurableEvent]) -> tuple[ModelRequest, ...]:
    return tuple(event.request for event in events if isinstance(event, Model.RequestedEvent))


def derive_messages(events: Iterable[DurableEvent]) -> tuple[Message, ...]:
    return tuple(message for _, message in _derive_message_entries(events))


def _active_turn(events: tuple[DurableEvent, ...]) -> str | None:
    active_turn = None
    for event in events:
        if isinstance(event, Turn.StartedEvent):
            active_turn = event.turn_id
        elif isinstance(event, Turn.EndedEvent):
            active_turn = None
    return active_turn


def _visible_observations(events: tuple[DurableEvent, ...]) -> set[int]:
    """Offsets of the observations the final observation policy keeps per source."""
    max_observations = None
    observations: dict[str, list[int]] = {}
    for seq, event in enumerate(events):
        if isinstance(event, Observation.PolicyAppliedEvent):
            max_observations = event.max_observations
        elif isinstance(event, Observation.RecordedEvent):
            observations.setdefault(event.source, []).append(seq)
    visible: set[int] = set()
    for indices in observations.values():
        visible.update(indices if max_observations is None else indices[-max_observations:])
    return visible


def _turn_offsets(events: tuple[DurableEvent, ...]) -> dict[int, str | None]:
    """The turn each event offset belongs to, including its start and end events."""
    offsets: dict[int, str | None] = {}
    current_turn = None
    for seq, event in enumerate(events):
        if isinstance(event, Turn.StartedEvent):
            current_turn = event.turn_id
        offsets[seq] = current_turn
        if isinstance(event, Turn.EndedEvent):
            current_turn = None
    return offsets


def _compact_entries(
    event: Compaction.AppliedEvent,
    seq: int,
    *,
    entries: list[tuple[int, Message]],
    originals: list[tuple[int, Message]],
    turn_offsets: dict[int, str | None],
) -> list[tuple[int, Message]]:
    """Replace summarized history with its summary, keeping preserved turns and inputs."""
    preserved = (*event.preserve_turns, *event.retained_turns)
    entries = [
        (offset, message)
        for offset, message in entries
        if (
            offset >= event.through
            or message.id == "system"
            or turn_offsets.get(offset) in preserved
            or offset in event.preserve_inputs
        )
        and not message.id.startswith("compaction:")
    ]
    retained_offsets = {offset for offset, _ in entries}
    entries.extend(
        (offset, message)
        for offset, message in originals
        if offset < event.through
        and (turn_offsets.get(offset) in preserved or offset in event.preserve_inputs)
        and offset not in retained_offsets
    )
    entries.sort(key=lambda item: -1 if item[1].id == "system" else item[0])
    position = 1 if entries and entries[0][1].id == "system" else 0
    entries.insert(
        position,
        (
            seq,
            SystemMessage(
                f"Conversation summary:\n{event.summary}",
                id=f"compaction:{event.id or seq}",
            ),
        ),
    )
    return entries


def _derive_message_entries(events: Iterable[DurableEvent]) -> tuple[tuple[int, Message], ...]:
    events = tuple(events)
    active_turn = _active_turn(events)
    visible_observations = _visible_observations(events)
    turn_offsets = _turn_offsets(events)
    entries: list[tuple[int, Message]] = []
    originals: list[tuple[int, Message]] = []

    def add(seq, message) -> None:
        entries.append((seq, message))
        originals.append((seq, message))

    for seq, event in enumerate(events):
        match event:
            case MessageEvents.SystemEvent(content=content):
                entries = [(offset, m) for offset, m in entries if m.id != "system"]
                if content:
                    entries.insert(0, (seq, SystemMessage(content, id="system")))
            case (
                MessageEvents.UserEvent(message=message)
                | MessageEvents.AssistantEvent(message=message)
            ):
                add(seq, message)
            case MessageEvents.AppendedEvent(message=message, lifetime=lifetime, turn_id=turn_id):
                if lifetime == MessageLifetime.SESSION or turn_id == active_turn:
                    add(seq, message)
            case Observation.RecordedEvent(message=message):
                if message.content and seq in visible_observations:
                    add(seq, message)
            case Tool.CallFinishedEvent(call_id=call_id, result=result):
                add(
                    seq,
                    ToolMessage(
                        result.content,
                        tool_call_id=call_id,
                        id=call_id,
                        status=result.status,
                        exit_code=result.exit_code,
                        revealed_tools=result.revealed_tools,
                    ),
                )
            case Compaction.AppliedEvent():
                entries = _compact_entries(
                    event, seq, entries=entries, originals=originals, turn_offsets=turn_offsets
                )
    return tuple(entries)
