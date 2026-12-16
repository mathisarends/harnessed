from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from typing import TypedDict, Unpack

from harnessed.errors import SessionStateError
from harnessed.events import (
    AssistantMessageEvent,
    CompactionAppliedEvent,
    IncludedObservation,
    MessageAppendedEvent,
    MessageLifetime,
    ModelRequestedEvent,
    ObservationPolicyAppliedEvent,
    ObservationRecordedEvent,
    PluginValueChangedEvent,
    RecordedEvent,
    SpillExpiredEvent,
    StepEndedEvent,
    StepOutcome,
    StepStartedEvent,
    SystemMessageEvent,
    ToolCallFinishedEvent,
    TurnEndedEvent,
    TurnStartedEvent,
    UserMessageEvent,
)
from harnessed.models import AssistantMessage, Message, ModelRequest, SystemMessage, ToolMessage
from harnessed.models.messages import SpillRef
from harnessed.models.values import JSONValue

from .state import HistoryEntry, HistoryStep, SessionState
from .store import StoredConversation


class WorkingHistory:
    """Retained conversation values, independent of execution-event storage.

    Every stored message takes the next position: 0, 1, 2 and so on. Turn, step
    and compaction boundaries count the messages before them. The system prompt
    is configuration and takes none.
    """

    def __init__(self, state: SessionState | None = None) -> None:
        self._items: dict[int, HistoryEntry] = (
            {entry.position: entry for entry in state.history} if state is not None else {}
        )
        self._system: SystemMessage | None = None
        self.next_position = state.next_position if state is not None else 0
        self.plugin_values: dict[str, JSONValue] = (
            dict(state.plugin_values) if state is not None else {}
        )
        self._snapshot: tuple[Message, ...] | None = None
        self._turn: str | None = None
        self._step_start = 0
        self.completed_steps = list(state.steps) if state is not None else []
        self.max_observations = state.observation_limit if state is not None else None
        self._expired: dict[str, set[int]] = {}
        self._added = [self._items[pos] for pos in sorted(self._items)]

    def restore(self, conversation: StoredConversation) -> None:
        """Continue a stored conversation; its messages are not new ones."""
        checkpoint = conversation.checkpoint
        self._items = {entry.position: entry for entry in conversation.context}
        self._system = None
        self.next_position = checkpoint.next_position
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
        kept = sorted(pos for pos in self._items if pos < boundary)
        return tuple(kept)

    def settled(self) -> tuple[HistoryEntry, ...]:
        """Session messages up to the first tool batch that still lacks a result."""
        entries = [entry for entry in self.items() if entry.lifetime is MessageLifetime.SESSION]
        unanswered: dict[str, int] = {}
        for index, entry in enumerate(entries):
            if isinstance(entry.message, AssistantMessage):
                unanswered.update((call.id, index) for call in entry.message.tool_calls)
            elif isinstance(entry.message, ToolMessage):
                unanswered.pop(entry.message.tool_call_id, None)
        return tuple(entries[: min(unanswered.values(), default=len(entries))])

    def take_added(self) -> tuple[HistoryEntry, ...]:
        """Conversation messages recorded since the last call, in order."""
        added = tuple(self._added)
        self._added.clear()
        return added

    def apply(self, event: RecordedEvent) -> None:
        self._snapshot = None
        if isinstance(event, _BOUNDARY_EVENTS):
            self._apply_boundary(event)
        elif isinstance(event, _MESSAGE_EVENTS):
            self._apply_message(event)
        else:
            self._apply_context(event)

    def items(self) -> tuple[HistoryEntry, ...]:
        """The latest summary, then conversation messages in position order."""

        def position(item: HistoryEntry) -> int:
            return -1 if item.summary else item.position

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
            if entry.position >= batch or (
                isinstance(message, SystemMessage) and not entry.summary
            ):
                continue
            if isinstance(message, AssistantMessage):
                # Signed replay data and reasoning belong to the originating model.
                message = replace(message, provider_state=None, reasoning="")
            elif isinstance(message, ToolMessage):
                message = replace(message, revealed_tools=())
            retained.append(
                HistoryEntry(
                    len(retained), message, resources=entry.resources, summary=entry.summary
                )
            )
        return tuple(retained)

    def snapshot(self) -> tuple[Message, ...]:
        if self._snapshot is None:
            messages = tuple(item.message for item in self.items())
            self._snapshot = messages if self._system is None else (self._system, *messages)
        return self._snapshot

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
                or (isinstance(entry.message, SystemMessage) and not entry.summary)
            ):
                return position
        return len(self._items)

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

    def _apply_boundary(self, event: RecordedEvent) -> None:
        match event:
            case TurnStartedEvent():
                self._turn = event.turn_id
            case StepStartedEvent():
                self._step_start = self.next_position
            case StepEndedEvent():
                # A completed step without a message has nothing to retain or compact.
                if event.reason is StepOutcome.COMPLETED and self.next_position > self._step_start:
                    self.completed_steps.append(
                        HistoryStep(event.turn_id, self._step_start, self.next_position)
                    )
            case TurnEndedEvent():
                self._items = {
                    pos: item
                    for pos, item in self._items.items()
                    if item.lifetime != MessageLifetime.TURN
                }
                self._turn = None
            case CompactionAppliedEvent():
                self._items = {item.position: item for item in self._compacted(event)}
                self._expired = {
                    path: kept
                    for path, positions in self._expired.items()
                    if (kept := positions & self._items.keys())
                }
                self.completed_steps = [
                    step for step in self.completed_steps if step.boundary > event.through
                ]

    def _apply_message(self, event: RecordedEvent) -> None:
        match event:
            case SystemMessageEvent():
                self._system = None
                if event.content:
                    self._system = SystemMessage(event.content, id="system")
            case UserMessageEvent() | AssistantMessageEvent():
                self._put(event.message, is_input=isinstance(event, UserMessageEvent))
            case ToolCallFinishedEvent():
                self._put(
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
            case MessageAppendedEvent():
                self._put(event.message, lifetime=event.lifetime, is_input=True)

    def _apply_context(self, event: RecordedEvent) -> None:
        match event:
            case PluginValueChangedEvent():
                self.plugin_values[event.key] = event.value
            case ObservationRecordedEvent():
                if event.message.content:
                    self._put(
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
            case ObservationPolicyAppliedEvent():
                self.max_observations = event.max_observations
                self._limit_observations()
            case SpillExpiredEvent():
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

    def _compacted(self, applied: CompactionAppliedEvent) -> tuple[HistoryEntry, ...]:
        preserved = (*applied.preserve_turns, *applied.retained_turns)
        conversation = self.items()
        kept = [
            item
            for item in conversation
            if (
                item.position >= applied.through
                or item.turn_id in preserved
                or item.position in applied.preserve_inputs
            )
            and not item.summary
        ]
        resources = tuple(dict.fromkeys(ref for item in conversation for ref in item.resources))
        position = self._allocate()
        summary = HistoryEntry(
            position,
            SystemMessage(
                f"Conversation summary:\n{applied.summary}",
                id=f"compaction:{applied.id or position}",
            ),
            resources=resources,
            summary=True,
        )
        self._added.append(summary)
        return (*kept, summary)

    def _allocate(self) -> int:
        position = self.next_position
        self.next_position += 1
        return position

    def _put(self, message: Message, **metadata: Unpack[_EntryMetadata]) -> None:
        entry = HistoryEntry(self._allocate(), message, self._turn, **metadata)
        for ref in entry.resources:
            # The same output was produced again, so its text is available again.
            self._expired.pop(ref.path, None)
        self._items[entry.position] = entry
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


_SYSTEM_OFFSET = -1
"""Where an event-derived conversation keeps the system prompt, before every position."""


_BOUNDARY_EVENTS = (
    TurnStartedEvent,
    StepStartedEvent,
    StepEndedEvent,
    TurnEndedEvent,
    CompactionAppliedEvent,
)


_MESSAGE_EVENTS = (
    SystemMessageEvent,
    UserMessageEvent,
    AssistantMessageEvent,
    ToolCallFinishedEvent,
    MessageAppendedEvent,
)


_RECORDING_EVENTS = (
    UserMessageEvent,
    AssistantMessageEvent,
    ToolCallFinishedEvent,
    MessageAppendedEvent,
    CompactionAppliedEvent,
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


def derive_requests(events: Iterable[RecordedEvent]) -> tuple[ModelRequest, ...]:
    return tuple(event.request for event in events if isinstance(event, ModelRequestedEvent))


def derive_messages(events: Iterable[RecordedEvent]) -> tuple[Message, ...]:
    return tuple(message for _, message in _derive_message_entries(events))


def _active_turn(events: tuple[RecordedEvent, ...]) -> str | None:
    active_turn = None
    for event in events:
        if isinstance(event, TurnStartedEvent):
            active_turn = event.turn_id
        elif isinstance(event, TurnEndedEvent):
            active_turn = None
    return active_turn


def _visible_observations(events: tuple[RecordedEvent, ...]) -> set[int]:
    """Indices of the observations the final observation policy keeps per source."""
    max_observations = None
    observations: dict[str, list[int]] = {}
    for index, event in enumerate(events):
        if isinstance(event, ObservationPolicyAppliedEvent):
            max_observations = event.max_observations
        elif isinstance(event, ObservationRecordedEvent):
            observations.setdefault(event.source, []).append(index)
    visible: set[int] = set()
    for indices in observations.values():
        visible.update(indices if max_observations is None else indices[-max_observations:])
    return visible


def _positions(events: tuple[RecordedEvent, ...]) -> dict[int, tuple[int, str | None]]:
    """The message position and turn of each event that records a message, by event index."""
    positions: dict[int, tuple[int, str | None]] = {}
    turn = None
    for index, event in enumerate(events):
        match event:
            case TurnStartedEvent():
                turn = event.turn_id
            case TurnEndedEvent():
                turn = None
            case ObservationRecordedEvent() if event.message.content:
                positions[index] = (len(positions), turn)
            case _ if isinstance(event, _RECORDING_EVENTS):
                positions[index] = (len(positions), turn)
    return positions


def _compact_entries(
    event: CompactionAppliedEvent,
    position: int,
    *,
    entries: list[tuple[int, Message]],
    originals: list[tuple[int, Message]],
    turns: dict[int, str | None],
    summaries: set[int],
) -> list[tuple[int, Message]]:
    """Replace summarized history with its summary, keeping preserved turns and inputs.

    The system prompt sits at ``_SYSTEM_OFFSET`` and earlier summaries at the
    offsets in ``summaries``; message IDs decide neither.
    """
    preserved = (*event.preserve_turns, *event.retained_turns)
    entries = [
        (offset, message)
        for offset, message in entries
        if (
            offset >= event.through
            or offset == _SYSTEM_OFFSET
            or turns.get(offset) in preserved
            or offset in event.preserve_inputs
        )
        and offset not in summaries
    ]
    retained_offsets = {offset for offset, _ in entries}
    entries.extend(
        (offset, message)
        for offset, message in originals
        if offset < event.through
        and (turns.get(offset) in preserved or offset in event.preserve_inputs)
        and offset not in retained_offsets
    )
    entries.sort(key=lambda item: item[0])
    index = 1 if entries and entries[0][0] == _SYSTEM_OFFSET else 0
    entries.insert(
        index,
        (
            position,
            SystemMessage(
                f"Conversation summary:\n{event.summary}",
                id=f"compaction:{event.id or position}",
            ),
        ),
    )
    return entries


def _derive_message_entries(events: Iterable[RecordedEvent]) -> tuple[tuple[int, Message], ...]:
    events = tuple(events)
    active_turn = _active_turn(events)
    visible_observations = _visible_observations(events)
    positions = _positions(events)
    turns = dict(positions.values())
    summaries = {
        positions[index][0]
        for index, event in enumerate(events)
        if isinstance(event, CompactionAppliedEvent)
    }
    entries: list[tuple[int, Message]] = []
    originals: list[tuple[int, Message]] = []

    def add(index: int, message: Message) -> None:
        position, _ = positions[index]
        entries.append((position, message))
        originals.append((position, message))

    for index, event in enumerate(events):
        match event:
            case SystemMessageEvent(content=content):
                entries = [(offset, m) for offset, m in entries if offset != _SYSTEM_OFFSET]
                if content:
                    entries.insert(0, (_SYSTEM_OFFSET, SystemMessage(content, id="system")))
            case UserMessageEvent(message=message) | AssistantMessageEvent(message=message):
                add(index, message)
            case MessageAppendedEvent(message=message, lifetime=lifetime, turn_id=turn_id):
                if lifetime == MessageLifetime.SESSION or turn_id == active_turn:
                    add(index, message)
            case ObservationRecordedEvent(message=message):
                if message.content and index in visible_observations:
                    add(index, message)
            case ToolCallFinishedEvent(call_id=call_id, result=result):
                add(
                    index,
                    ToolMessage(
                        result.content,
                        tool_call_id=call_id,
                        id=call_id,
                        status=result.status,
                        exit_code=result.exit_code,
                        revealed_tools=result.revealed_tools,
                    ),
                )
            case CompactionAppliedEvent():
                position, _ = positions[index]
                entries = _compact_entries(
                    event,
                    position,
                    entries=entries,
                    originals=originals,
                    turns=turns,
                    summaries=summaries,
                )
    return tuple(entries)
