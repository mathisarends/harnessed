import hashlib
import json
from bisect import bisect_left
from collections.abc import Iterable, Iterator
from dataclasses import field, replace
from typing import Annotated, ClassVar, Self

from pydantic import Field, ValidationError
from pydantic.dataclasses import dataclass

from harnessed.errors import SessionFormatError
from harnessed.events import IncludedObservation, MessageLifetime
from harnessed.models import (
    AssistantMessage,
    ImageReference,
    Message,
    SystemMessage,
    ToolMessage,
)
from harnessed.models.assets import AssetRef, AssetValue
from harnessed.models.messages import Content, SpillRef
from harnessed.models.values import JSONMapping
from harnessed.sessions.projections import ChildSession, delegation_runs

from .documents import STORAGE_CONFIG, StoredValue
from .files import TextValue
from .records import ParentLink


@dataclass(frozen=True, config=STORAGE_CONFIG)
class HistoryEntry:
    """One message of the conversation; ``position`` counts the messages before it.

    ``summary`` marks the system message that compaction wrote in place of the
    messages it summarized. It leads the conversation the model sees. A message
    ID never decides this, so an application may choose any ID for its messages.
    """

    position: Annotated[int, Field(ge=0)]
    message: Message
    turn_id: str | None = None
    lifetime: MessageLifetime = MessageLifetime.SESSION
    observation: IncludedObservation | None = None
    resources: tuple[SpillRef, ...] = ()
    is_input: bool = False
    summary: bool = False


@dataclass(frozen=True, config=STORAGE_CONFIG)
class HistoryTurn:
    id: str
    boundary: Annotated[int, Field(ge=0)]


@dataclass(frozen=True, config=STORAGE_CONFIG)
class HistoryStep:
    """A completed model/tool batch retained independently of execution buffers."""

    turn_id: str
    start: Annotated[int, Field(ge=0)]
    boundary: Annotated[int, Field(ge=1)]


def images(contents: Iterable[Content]) -> set[AssetRef]:
    found: set[AssetRef] = set()
    for content in contents:
        if not isinstance(content, str):
            found.update(part.asset for part in content if isinstance(part, ImageReference))
    return found


def image_refs(entries: Iterable[HistoryEntry]) -> set[AssetRef]:
    return images(entry.message.content for entry in entries)


def resource_refs(entries: Iterable[HistoryEntry]) -> Iterator[SpillRef]:
    for entry in entries:
        yield from entry.resources


def validate_conversation_message_id(message_id: str) -> None:
    """Keep the system prompt's ID out of the conversation.

    Requests carry the system prompt as ``SystemMessage(id="system")``, and
    messages are matched by ID, so no conversation message may reuse it.
    """
    if message_id == "system":
        raise ValueError(f"Message ID {message_id!r} is reserved for the system prompt")


def _check_tool_pairs(history: tuple[HistoryEntry, ...]) -> None:
    """Require conversation-only messages whose tool calls are answered in order."""
    pending: set[str] = set()
    for entry in history:
        message = entry.message
        validate_conversation_message_id(message.id)
        if isinstance(message, AssistantMessage):
            if pending:
                raise ValueError("Tool calls must be answered before the next assistant")
            for call in message.tool_calls:
                if call.id in pending:
                    raise ValueError("A tool batch cannot contain duplicate call identities")
                pending.add(call.id)
        elif isinstance(message, ToolMessage):
            if message.tool_call_id not in pending:
                raise ValueError("Tool results must match a retained tool call")
            pending.remove(message.tool_call_id)
    if pending:
        raise ValueError("A snapshot cannot contain unanswered tool calls")


@dataclass(frozen=True, config=STORAGE_CONFIG)
class SessionState(StoredValue):
    """An immutable conversation that excludes any unfinished tool batch.

    Configuration, permissions, queued work and live resources belong to the
    new session. Importing this value never executes historical tools.
    """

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
        """The position of the next message after this conversation."""
        return max(
            0,
            self.compacted_through,
            *(entry.position + 1 for entry in self.history),
            *(turn.boundary for turn in self.turns),
            *(step.boundary for step in self.steps),
        )

    @classmethod
    def from_messages(
        cls, messages: Iterable[Message], *, assets: Iterable[AssetValue] = ()
    ) -> Self:
        """Start a conversation from application-owned messages, oldest first.

        The messages become retained history outside any recorded turn or step.
        Compaction can summarize this prefix before the first model call.
        ``assets`` supplies the bytes
        of every ``ImageReference`` in the messages and nothing else. Agent
        configuration stays out of history, so a ``SystemMessage`` is rejected,
        and so is a tool call without its result: importing never executes tools.
        """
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
        """Read a conversation, including summaries exported by Harnessed 0.37."""
        state = super().from_json(payload)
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
            raise ValueError("Child and delegation call identities must be unique")
        if self.parent is not None and not 1 <= self.parent.depth <= self.parent.depth_limit:
            raise ValueError("A child requires one valid parent link")

    def _check_history_order(self) -> None:
        positions = [entry.position for entry in self.history]
        if len(set(positions)) != len(positions):
            raise ValueError("History positions must be unique")
        if any(entry.lifetime != MessageLifetime.SESSION for entry in self.history):
            raise ValueError("A snapshot cannot contain turn-scoped messages")
        turn_ids = {turn.id for turn in self.turns}
        if len(turn_ids) != len(self.turns):
            raise ValueError("Retained turn identities must be unique")
        previous = 0
        for step in self.steps:
            if not previous <= step.start < step.boundary:
                raise ValueError("Retained steps must be ordered, disjoint completed batches")
            if step.turn_id not in turn_ids:
                raise ValueError("Retained steps must belong to available turns")
            previous = step.boundary
        if not set(self.preserved_turns) <= turn_ids:
            raise ValueError("Pinned turns must be present in the snapshot")

    def _check_summary(self) -> None:
        summaries = [entry for entry in self.history if entry.summary]
        if len(summaries) > 1:
            raise ValueError("A conversation has at most one current summary")
        if any(not isinstance(entry.message, SystemMessage) for entry in summaries):
            raise ValueError("A summary must be a system message")

    def _check_resources(self) -> None:
        refs = image_refs(self.history)
        if refs != {value.ref for value in self.assets} or len(refs) != len(self.assets):
            raise ValueError("Snapshot images must exactly match retained references")
        resources = {ref.path: ref for ref in resource_refs(self.history)}
        file_keys = {value.key for value in self.files}
        if len(file_keys) != len(self.files):
            raise ValueError("Snapshot text resources must be unique")
        if resources.keys() != file_keys:
            raise ValueError("Snapshot text resources must match retained references")
        for value in self.files:
            if (
                hashlib.sha256(value.text.encode("utf-8")).hexdigest()
                != resources[value.key].sha256
            ):
                raise ValueError("Snapshot text resource integrity check failed")


def renumbered(state: SessionState) -> SessionState:
    """Number the messages 0, 1, 2 and move every boundary with them.

    A state can lack messages that were dropped from what the model sees, such as
    turn-scoped messages. A session that continues it stores its messages without gaps.
    """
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


def _could_be_summary(entry: HistoryEntry) -> bool:
    return (
        not entry.summary
        and isinstance(entry.message, SystemMessage)
        and entry.message.id.startswith("compaction:")
    )


def _validation_reason(error: ValidationError | ValueError | TypeError) -> str:
    """Name the violated invariant instead of the wrapped validation report."""
    if isinstance(error, ValidationError):
        return "; ".join(
            str(detail["msg"]).removeprefix("Value error, ") for detail in error.errors()
        )
    return str(error)
