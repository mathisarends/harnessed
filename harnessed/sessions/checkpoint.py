import json
import logging
from collections.abc import Mapping
from dataclasses import field
from typing import Annotated, ClassVar, Self

from pydantic import Field, NonNegativeInt
from pydantic.dataclasses import dataclass

from harnessed.errors import SessionFormatError
from harnessed.events import (
    AssistantMessageEvent,
    ControlState,
    ModelRequestedEvent,
    StepOutcome,
    StepToolsSelectedEvent,
)
from harnessed.models import (
    AssetValue,
    JSONMapping,
    JSONValue,
    ModelInfo,
    ModelUsage,
    OutputMode,
    RetryKind,
    StopReason,
    ToolRequirement,
    ToolResult,
    ToolStatus,
)

from .documents import STORAGE_CONFIG, StoredDocument, StoredValue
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


@dataclass(frozen=True, config=STORAGE_CONFIG, slots=True)
class StoredMessage(HistoryEntry, StoredValue):
    __hash__ = None
    _document_name: ClassVar[str] = "stored message"

    user_instruction: str | None = field(default=None, kw_only=True)
    assets: tuple[AssetValue, ...] = field(default=(), kw_only=True)
    files: tuple[TextValue, ...] = field(default=(), kw_only=True)


@dataclass(frozen=True, config=STORAGE_CONFIG, slots=True)
class StepSpan:
    start: Position
    boundary: Position


@dataclass(frozen=True, config=STORAGE_CONFIG, slots=True)
class TurnSpan:
    id: str
    boundary: int | None = None
    steps: tuple[StepSpan, ...] = ()


@dataclass(frozen=True, config=STORAGE_CONFIG, slots=True)
class EarlierStep:
    start: Position
    outcome: StepOutcome
    answered: bool


@dataclass(frozen=True, config=STORAGE_CONFIG, slots=True)
class RequestCheckpoint:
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


@dataclass(frozen=True, config=STORAGE_CONFIG, slots=True)
class ReplyCheckpoint:
    message_id: str
    stop_reason: StopReason | None = None
    interrupted: bool = False
    local_tools: bool = False

    @classmethod
    def of(cls, event: AssistantMessageEvent | StepToolsSelectedEvent) -> Self:
        return cls(
            event.message.id,
            stop_reason=event.stop_reason,
            interrupted=event.interrupted,
            local_tools=isinstance(event, StepToolsSelectedEvent),
        )


@dataclass(frozen=True, config=STORAGE_CONFIG, slots=True)
class NestedCallCheckpoint:
    id: str
    parent_id: str
    summary: str
    started: bool = False
    retryable: bool = False
    status: ToolStatus | None = None
    finished: bool = False


@dataclass(frozen=True, config=STORAGE_CONFIG, slots=True)
class CallCheckpoint:
    id: str
    requested: bool = False
    started: bool = False
    retryable: bool = False
    receipt: ToolResult | None = None
    finished: bool = False
    break_chain: bool = False
    nested: tuple[NestedCallCheckpoint, ...] = ()


@dataclass(frozen=True, config=STORAGE_CONFIG, slots=True)
class StepCheckpoint:
    number: int
    start: int
    outcome: StepOutcome | None = None
    request: RequestCheckpoint | None = None
    reply: ReplyCheckpoint | None = None
    accepted: tuple[AcceptedOutput, ...] = ()
    rejected: tuple[RejectedOutput, ...] = ()
    calls: tuple[CallCheckpoint, ...] = ()


@dataclass(frozen=True, config=STORAGE_CONFIG, slots=True)
class TurnCheckpoint:
    start: TurnStart
    usage: ModelUsage | None = None
    model_requests: int = 0
    earlier: tuple[EarlierStep, ...] = ()
    latest: StepCheckpoint | None = None
    output_failures: NonNegativeInt = 0
    active_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0.0


@dataclass(frozen=True, config=STORAGE_CONFIG, slots=True)
class SessionCheckpoint(StoredValue):
    __hash__ = None
    _document_name: ClassVar[str] = "session checkpoint"

    session_id: Annotated[str, Field(min_length=1)]
    next_position: Position = 0
    turns: tuple[TurnSpan, ...] = ()
    turns_since_compaction: int = 0
    compacted_through: Position = 0
    retained: tuple[Position, ...] = ()
    preserved_turns: tuple[str, ...] = ()
    observation_limit: Annotated[int, Field(ge=1)] | None = None
    expired_files: tuple[str, ...] = ()
    user_instructions: tuple[str, ...] = ()
    plugin_values: JSONMapping = field(default_factory=dict)
    control: ControlState = ControlState.ACTIVE
    keep_inbox: bool = False
    inbox: tuple[QueuedInput, ...] = ()
    pending_approvals: tuple[PendingApproval, ...] = ()
    grants: tuple[ApprovalGrant, ...] = ()
    children: tuple[ChildSession, ...] = ()
    parent: ParentLink | None = None
    turn: TurnCheckpoint | None = None
    assets: tuple[AssetValue, ...] = ()

    @classmethod
    def salvage(cls, document: StoredDocument, *, session_id: str) -> Self:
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
    if "state" in fields and "sequence" in fields:
        raise SessionFormatError(
            "This session was stored by Harnessed 0.37 or earlier and cannot be reopened"
        )
