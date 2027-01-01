import hashlib
import json
from bisect import bisect_left
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import field, replace
from typing import Annotated, ClassVar, Self

from pydantic import Discriminator, Field, Tag, ValidationError
from pydantic.dataclasses import dataclass

from harnessed.errors import RecordError, SessionFormatError
from harnessed.events import (
    CompactionAppliedEvent,
    IncludedObservation,
    InstructionUpdate,
    MessageLifetime,
)
from harnessed.models import (
    AssetRef,
    AssetValue,
    AssistantMessage,
    ImageReference,
    JSONMapping,
    Message,
    Role,
    SystemMessage,
    ToolMessage,
    UserMessage,
)
from harnessed.models.messages import Content, SpillRef

from .documents import STORAGE_CONFIG, StoredValue, read_document
from .files import TextValue
from .projections import ChildSession, delegation_runs
from .records import ParentLink

_LEGACY_TYPE_KEY = "role"


def _message_type(value: object) -> object:
    if isinstance(value, Mapping):
        return value.get("type", value.get(_LEGACY_TYPE_KEY))
    return getattr(value, "type", None)


type _RetainedMessage = Annotated[
    Annotated[SystemMessage, Tag(Role.SYSTEM)]
    | Annotated[UserMessage, Tag(Role.USER)]
    | Annotated[AssistantMessage, Tag(Role.ASSISTANT)]
    | Annotated[ToolMessage, Tag(Role.TOOL)],
    Discriminator(_message_type),
]


@dataclass(frozen=True, config=STORAGE_CONFIG, slots=True)
class HistoryEntry:
    position: Annotated[int, Field(ge=0)]
    message: _RetainedMessage
    turn_id: str | None = None
    lifetime: MessageLifetime = MessageLifetime.SESSION
    observation: IncludedObservation | None = None
    resources: tuple[SpillRef, ...] = ()
    is_input: bool = False
    summary: bool = False
    instructions: InstructionUpdate | None = None


@dataclass(frozen=True, config=STORAGE_CONFIG, slots=True)
class HistoryTurn:
    id: str
    boundary: Annotated[int, Field(ge=0)]


@dataclass(frozen=True, config=STORAGE_CONFIG, slots=True)
class HistoryStep:
    turn_id: str
    start: Annotated[int, Field(ge=0)]
    boundary: Annotated[int, Field(ge=1)]


def image_refs(entries: Iterable[HistoryEntry]) -> set[AssetRef]:
    return images(entry.message.content for entry in entries)


def images(contents: Iterable[Content]) -> set[AssetRef]:
    found: set[AssetRef] = set()
    for content in contents:
        if not isinstance(content, str):
            found.update(part.asset for part in content if isinstance(part, ImageReference))
    return found


def instruction_updates(entries: Iterable[HistoryEntry]) -> dict[str, HistoryEntry]:
    return {entry.instructions.source: entry for entry in entries if entry.instructions is not None}


def outdated_instructions(entries: tuple[HistoryEntry, ...]) -> frozenset[str]:
    current = {entry.position for entry in instruction_updates(entries).values()}
    return frozenset(
        entry.message.id
        for entry in entries
        if entry.instructions is not None and entry.position not in current
    )


def resource_refs(entries: Iterable[HistoryEntry]) -> Iterator[SpillRef]:
    for entry in entries:
        yield from entry.resources


def validate_conversation_message_id(message_id: str) -> None:
    if message_id == "system":
        raise RecordError(f"Message ID {message_id!r} is reserved for the system prompt")


def _check_tool_pairs(history: tuple[HistoryEntry, ...]) -> None:
    pending: set[str] = set()
    for entry in history:
        message = entry.message
        validate_conversation_message_id(message.id)
        match message:
            case AssistantMessage():
                if pending:
                    raise RecordError("Tool calls must be answered before the next assistant")
                for call in message.tool_calls:
                    if call.id in pending:
                        raise RecordError("A tool batch cannot contain duplicate call identities")
                    pending.add(call.id)
            case ToolMessage():
                if message.tool_call_id not in pending:
                    raise RecordError("Tool results must match a retained tool call")
                pending.remove(message.tool_call_id)
            case _:
                pass
    if pending:
        raise RecordError("A snapshot cannot contain unanswered tool calls")


@dataclass(frozen=True, config=STORAGE_CONFIG, slots=True)
class SessionState(StoredValue):
    __hash__ = None
    _document_name: ClassVar[str] = "conversation state"

    history: tuple[HistoryEntry, ...] = ()
    user_instructions: tuple[str, ...] = field(default=(), kw_only=True)
    plugin_values: JSONMapping = field(default_factory=dict)
    turns: tuple[HistoryTurn, ...] = ()
    steps: tuple[HistoryStep, ...] = ()
    turns_since_compaction: Annotated[int, Field(ge=0)] = 0
    compacted_through: Annotated[int, Field(ge=0)] = 0
    preserved_turns: tuple[str, ...] = ()
    observation_limit: Annotated[int, Field(ge=1)] | None = None
    assets: tuple[AssetValue, ...] = ()
    files: tuple[TextValue, ...] = ()
    children: tuple[ChildSession, ...] = ()
    parent: ParentLink | None = None

    def __post_init__(self) -> None:
        self._check_links()
        self._check_history_order()
        self._check_summary()
        _check_tool_pairs(self.history)
        self._check_resources()

    @property
    def next_position(self) -> int:
        positions = [0, self.compacted_through]
        positions.extend(entry.position + 1 for entry in self.history)
        positions.extend(turn.boundary for turn in self.turns)
        positions.extend(step.boundary for step in self.steps)
        return max(positions)

    @classmethod
    def from_messages(
        cls, messages: Iterable[Message], *, assets: Iterable[AssetValue] = ()
    ) -> Self:
        retained = tuple(messages)
        if any(isinstance(message, SystemMessage) for message in retained):
            raise SessionFormatError(
                "Invalid conversation history: configure system instructions on the agent"
            )
        values = {value.ref: value for value in assets}
        try:
            history = tuple(
                HistoryEntry(position, message) for position, message in enumerate(retained)
            )
            return cls(history=history, assets=tuple(values.values()))
        except (ValidationError, ValueError, TypeError) as error:
            reason = _validation_reason(error)
            raise SessionFormatError(f"Invalid conversation history: {reason}") from error

    @classmethod
    def from_json(cls, payload: str | bytes) -> Self:
        state = read_document(cls, payload, name=cls._document_name)
        candidates = [i for i, entry in enumerate(state.history) if _could_be_summary(entry)]
        if not candidates:
            return state
        entries = json.loads(payload)["history"]
        missing = [index for index in candidates if "summary" not in entries[index]]
        if not missing:
            return state
        history = list(state.history)
        for index in missing:
            history[index] = replace(history[index], summary=True)
        try:
            return replace(state, history=tuple(history))
        except ValidationError as error:
            reason = _validation_reason(error)
            raise SessionFormatError(f"Invalid conversation state: {reason}") from error

    def _check_links(self) -> None:
        runs = list(delegation_runs(self.children))
        if len({child.id for child in self.children}) != len(self.children) or len(
            {run.call_id for run in runs}
        ) != len(runs):
            raise RecordError("Child and delegation call identities must be unique")
        if self.parent is not None and not 1 <= self.parent.depth <= self.parent.depth_limit:
            raise RecordError("A child requires one valid parent link")

    def _check_history_order(self) -> None:
        positions = [entry.position for entry in self.history]
        if len(set(positions)) != len(positions):
            raise RecordError("History positions must be unique")
        if any(entry.lifetime != MessageLifetime.SESSION for entry in self.history):
            raise RecordError("A snapshot cannot contain turn-scoped messages")
        turn_ids = {turn.id for turn in self.turns}
        if len(turn_ids) != len(self.turns):
            raise RecordError("Retained turn identities must be unique")
        previous = 0
        for step in self.steps:
            if not previous <= step.start < step.boundary:
                raise RecordError("Retained steps must be ordered, disjoint completed batches")
            if step.turn_id not in turn_ids:
                raise RecordError("Retained steps must belong to available turns")
            previous = step.boundary
        if not set(self.preserved_turns) <= turn_ids:
            raise RecordError("Pinned turns must be present in the snapshot")

    def _check_summary(self) -> None:
        summaries = [entry for entry in self.history if entry.summary]
        if len(summaries) > 1:
            raise RecordError("A conversation has at most one current summary")
        if any(not _holds_summary(entry.message) for entry in summaries):
            raise RecordError("A summary must be a system message or a provider's compaction")

    def _check_resources(self) -> None:
        refs = image_refs(self.history)
        if refs != {value.ref for value in self.assets} or len(refs) != len(self.assets):
            raise RecordError("Snapshot images must exactly match retained references")
        resources = {ref.path: ref for ref in resource_refs(self.history)}
        file_keys = {value.key for value in self.files}
        if len(file_keys) != len(self.files):
            raise RecordError("Snapshot text resources must be unique")
        if resources.keys() != file_keys:
            raise RecordError("Snapshot text resources must match retained references")
        for value in self.files:
            if (
                hashlib.sha256(value.text.encode("utf-8")).hexdigest()
                != resources[value.key].sha256
            ):
                raise RecordError("Snapshot text resource integrity check failed")


def summary_message(
    applied: CompactionAppliedEvent, *, position: int
) -> SystemMessage | AssistantMessage:
    message_id = f"compaction:{applied.id or position}"
    if applied.provider_state is not None:
        return AssistantMessage(
            applied.summary, id=message_id, provider_state=applied.provider_state
        )
    return SystemMessage(f"Conversation summary:\n{applied.summary}", id=message_id)


def conversation_order(
    entries: Iterable[HistoryEntry], *, compacted_through: int
) -> tuple[HistoryEntry, ...]:
    def place(entry: HistoryEntry) -> tuple[int, bool]:
        return (compacted_through, False) if entry.summary else (entry.position, True)

    return tuple(sorted(entries, key=place))


def renumbered(state: SessionState) -> SessionState:
    if state.next_position == len(state.history):
        return state
    positions = sorted(entry.position for entry in state.history)

    def moved(boundary: int) -> int:
        return bisect_left(positions, boundary)

    steps: list[HistoryStep] = []
    for step in state.steps:
        start = moved(step.start)
        boundary = moved(step.boundary)
        if start < boundary:
            steps.append(HistoryStep(step.turn_id, start, boundary))
    return replace(
        state,
        history=tuple(replace(entry, position=moved(entry.position)) for entry in state.history),
        turns=tuple(replace(turn, boundary=moved(turn.boundary)) for turn in state.turns),
        steps=tuple(steps),
        compacted_through=moved(state.compacted_through),
    )


def _holds_summary(message: Message) -> bool:
    if isinstance(message, AssistantMessage):
        return message.provider_state is not None and not message.tool_calls
    return isinstance(message, SystemMessage)


def _could_be_summary(entry: HistoryEntry) -> bool:
    return (
        not entry.summary
        and isinstance(entry.message, SystemMessage)
        and entry.message.id.startswith("compaction:")
    )


def _validation_reason(error: ValidationError | ValueError | TypeError) -> str:
    if isinstance(error, ValidationError):
        return "; ".join(
            str(detail["msg"]).removeprefix("Value error, ") for detail in error.errors()
        )
    return str(error)
