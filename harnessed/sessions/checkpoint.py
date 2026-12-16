import json
import logging
from collections.abc import Mapping
from dataclasses import field
from typing import Annotated, Self

from pydantic import Field, NonNegativeInt
from pydantic.dataclasses import dataclass

from harnessed.errors import SessionFormatError
from harnessed.events import ControlState, ModelRequestedEvent, StepOutcome
from harnessed.models import (
    ModelInfo,
    ModelUsage,
    OutputMode,
    RetryKind,
    StopReason,
    ToolRequirement,
    ToolResult,
)
from harnessed.models.assets import AssetValue
from harnessed.models.values import JSONMapping, JSONValue

from .documents import STORAGE_CONFIG, StoredDocument, StoredValue, decode
from .files import TextValue
from .projections import ChildSession
from .records import (
    AcceptedOutput,
    ApprovalGrant,
    ParentLink,
    PendingApproval,
    QueuedInput,
    RejectedOutput,
    TurnStart,
)
from .state import HistoryEntry

logger = logging.getLogger(__name__)

type Position = Annotated[int, Field(ge=0)]


@dataclass(frozen=True, config=STORAGE_CONFIG)
class StoredMessage(HistoryEntry, StoredValue):
    """One conversation message at its position, written once and never changed.

    ``assets`` and ``files`` hold the images and spilled tool output that this
    message was the first to use. ``user_instruction`` is the text the user sent
    when hooks or attachments changed the message itself.
    """

    __hash__ = None

    user_instruction: str | None = field(default=None, kw_only=True)
    assets: tuple[AssetValue, ...] = field(default=(), kw_only=True)
    files: tuple[TextValue, ...] = field(default=(), kw_only=True)

    @classmethod
    def from_dict(cls, payload: Mapping[str, JSONValue]) -> Self:
        """Validate a document returned by ``to_dict``."""
        return decode(cls, payload, name="stored message")

    @classmethod
    def from_json(cls, payload: str | bytes) -> Self:
        """Validate a document returned by ``to_json``."""
        return decode(cls, payload, name="stored message")


@dataclass(frozen=True, config=STORAGE_CONFIG)
class StepSpan:
    """The positions of one completed model and tool batch."""

    start: Position
    boundary: Position


@dataclass(frozen=True, config=STORAGE_CONFIG)
class TurnSpan:
    """Where a turn ends in the conversation; an open turn has no boundary yet."""

    id: str
    boundary: int | None = None
    steps: tuple[StepSpan, ...] = ()


@dataclass(frozen=True, config=STORAGE_CONFIG)
class EarlierStep:
    """A closed step of the open turn. Its messages are stored separately."""

    start: Position
    outcome: StepOutcome
    answered: bool


@dataclass(frozen=True, config=STORAGE_CONFIG)
class RequestCheckpoint:
    """What finishing an answered step still needs to know about its model request."""

    id: str
    model: ModelInfo
    final: bool = False
    output_mode: OutputMode | None = None
    retry_group_id: str | None = None
    retry_kind: RetryKind | None = None
    attempt: int = 1
    max_retries: int | None = None

    @classmethod
    def of(cls, event: ModelRequestedEvent) -> Self:
        schema = event.request.output_schema
        return cls(
            event.request_id,
            event.model,
            final=event.request.tool_requirement == ToolRequirement.no_tool(),
            output_mode=schema.mode if schema is not None else None,
            retry_group_id=event.retry_group_id,
            retry_kind=event.retry_kind,
            attempt=event.attempt,
            max_retries=event.max_retries,
        )


@dataclass(frozen=True, config=STORAGE_CONFIG)
class ReplyCheckpoint:
    message_id: str
    stop_reason: StopReason | None = None
    interrupted: bool = False


@dataclass(frozen=True, config=STORAGE_CONFIG)
class CallCheckpoint:
    """How far one tool call of the latest step got.

    ``receipt`` is the unreviewed execution result. A started call without one
    may or may not have acted; ``retryable`` records whether its tool allowed
    running it again when it started.
    """

    id: str
    requested: bool = False
    started: bool = False
    retryable: bool = False
    receipt: ToolResult | None = None
    finished: bool = False
    break_chain: bool = False


@dataclass(frozen=True, config=STORAGE_CONFIG)
class StepCheckpoint:
    """The latest step of the open turn, in enough detail to finish it."""

    number: int
    start: int
    outcome: StepOutcome | None = None
    request: RequestCheckpoint | None = None
    reply: ReplyCheckpoint | None = None
    accepted: tuple[AcceptedOutput, ...] = ()
    rejected: tuple[RejectedOutput, ...] = ()
    calls: tuple[CallCheckpoint, ...] = ()


@dataclass(frozen=True, config=STORAGE_CONFIG)
class TurnCheckpoint:
    """The open turn: how it started, what it has spent and where it stopped.

    ``active_seconds`` is the time the turn ran up to this commit, without
    pauses and without the time the session was closed.
    """

    start: TurnStart
    usage: ModelUsage | None = None
    model_requests: int = 0
    earlier: tuple[EarlierStep, ...] = ()
    latest: StepCheckpoint | None = None
    output_failures: NonNegativeInt = 0
    active_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0.0


@dataclass(frozen=True, config=STORAGE_CONFIG)
class SessionCheckpoint(StoredValue):
    """Everything a session needs to continue besides its messages.

    Each commit replaces the previous checkpoint. It holds the current state:
    which stored messages the model still sees, queued input, pending approvals,
    remembered grants, plugin values, subagents and the open turn. It does not
    repeat messages, so it stays small while the conversation grows.

    Reading is tolerant. Unknown fields are ignored, and a part that cannot be
    read is dropped with a warning, so the conversation still opens.
    """

    __hash__ = None

    session_id: Annotated[str, Field(min_length=1)]
    next_position: Position = 0
    turns: tuple[TurnSpan, ...] = ()
    turns_since_compaction: int = 0
    compacted_through: Position = 0
    retained: tuple[Position, ...] = ()
    """Messages before ``compacted_through`` that compaction kept for the model."""
    preserved_turns: tuple[str, ...] = ()
    observation_limit: Annotated[int, Field(ge=1)] | None = None
    expired_files: tuple[str, ...] = ()
    user_instructions: tuple[str, ...] = ()
    """User instructions that arrived with an imported ``SessionState``."""
    plugin_values: JSONMapping = field(default_factory=dict)
    control: ControlState = ControlState.ACTIVE
    keep_inbox: bool = False
    inbox: tuple[QueuedInput, ...] = ()
    pending_approvals: tuple[PendingApproval, ...] = ()
    grants: tuple[ApprovalGrant, ...] = ()
    """Remembered approvals that are still active, without their call arguments."""
    children: tuple[ChildSession, ...] = ()
    parent: ParentLink | None = None
    turn: TurnCheckpoint | None = None
    assets: tuple[AssetValue, ...] = ()
    """Images of queued input and unreviewed tool results, which no message holds yet."""

    @classmethod
    def from_dict(cls, payload: Mapping[str, JSONValue]) -> Self:
        """Validate a document returned by ``to_dict``."""
        return decode(cls, payload, name="session checkpoint")

    @classmethod
    def from_json(cls, payload: str | bytes) -> Self:
        """Validate a document returned by ``to_json``."""
        return decode(cls, payload, name="session checkpoint")

    @classmethod
    def salvage(cls, document: StoredDocument, *, session_id: str) -> Self:
        """Read what is readable of a stored checkpoint and drop the rest with a warning."""
        fields = _fields(document)
        if fields is None:
            logger.warning("The checkpoint of session %r is unreadable", session_id)
            return cls(session_id)
        _reject_journal(fields)
        identity = fields.get("session_id", session_id)
        if identity != session_id:
            raise SessionFormatError(f"The store returned another session for {session_id!r}")
        try:
            return cls.from_dict({**fields, "session_id": session_id})
        except SessionFormatError:
            readable = _readable_fields(cls, fields, session_id)
        dropped = sorted(fields.keys() - readable.keys() - {"session_id"})
        logger.warning(
            "Dropped unreadable checkpoint fields of session %r: %s",
            session_id,
            ", ".join(dropped),
        )
        return cls.from_dict({**readable, "session_id": session_id})


def _fields(document: StoredDocument) -> dict[str, JSONValue] | None:
    if isinstance(document, Mapping):
        return dict(document)
    try:
        value = json.loads(document)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _readable_fields(
    kind: type[SessionCheckpoint], fields: dict[str, JSONValue], session_id: str
) -> dict[str, JSONValue]:
    readable: dict[str, JSONValue] = {}
    for name, value in fields.items():
        try:
            kind.from_dict({name: value, "session_id": session_id})
        except SessionFormatError:
            continue
        readable[name] = value
    return readable


def _reject_journal(fields: dict[str, JSONValue]) -> None:
    """A snapshot from 0.37 would otherwise open as an empty conversation."""
    if "state" in fields and "sequence" in fields:
        raise SessionFormatError(
            "This session was stored by Harnessed 0.37 or earlier and cannot be reopened"
        )
