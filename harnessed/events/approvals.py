from dataclasses import field
from enum import StrEnum
from typing import Literal

from pydantic.dataclasses import dataclass

from harnessed.errors import RecordError
from harnessed.models import (
    VALUE_CONFIG,
    ApprovalResponse,
    ApprovalSource,
    Decision,
    ExecutionContext,
    ReviewOutcome,
    ToolCall,
)

from .base import Identifier, RecordedEvent, TransientEvent
from .kinds import EventKind


class ApprovalStatus(StrEnum):
    ANSWERED = "answered"
    INTERRUPTED = "interrupted"
    UNAVAILABLE = "unavailable"


class PolicySource(StrEnum):
    POLICY = "policy"
    APPROVAL = "approval"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ApprovalRequestedEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.APPROVAL_REQUESTED] = field(
        default=EventKind.APPROVAL_REQUESTED, kw_only=True
    )
    request_id: Identifier
    call: ToolCall
    reason: str
    scope: Identifier
    grant_id: str | None = None
    identity: str | None = None
    execution: ExecutionContext | None = field(default=None, kw_only=True)
    human: bool = field(default=False, kw_only=True)
    review: ReviewOutcome | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        if self.human and self.grant_id is not None:
            raise RecordError("Human confirmation requires a fresh answer")

    def allow(self, *, remember: bool = False) -> ApprovalResponse:
        return ApprovalResponse(Decision.ALLOW, remember=remember)

    def deny(self) -> Decision:
        return Decision.DENY


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ApprovalResolvedEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.APPROVAL_RESOLVED] = field(
        default=EventKind.APPROVAL_RESOLVED, kw_only=True
    )
    request_id: Identifier
    decision: Decision | None = None
    remember: bool = field(default=False, kw_only=True)
    status: ApprovalStatus = ApprovalStatus.ANSWERED
    reason: str | None = None
    source: ApprovalSource | None = field(default=None, kw_only=True)
    review: ReviewOutcome | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        self._check_remembered()
        if not self._settled():
            raise RecordError("Approval must be answered, interrupted or unavailable")

    def _check_remembered(self) -> None:
        if not self.remember:
            return
        if self.decision is not Decision.ALLOW:
            raise RecordError("Only allow decisions can be remembered")
        if self.source is ApprovalSource.REVIEWER:
            raise RecordError("Reviewer approval applies to one request")

    def _settled(self) -> bool:
        if self.status == ApprovalStatus.ANSWERED:
            return self.decision in (Decision.ALLOW, Decision.DENY)
        return (
            self.status in (ApprovalStatus.INTERRUPTED, ApprovalStatus.UNAVAILABLE)
            and self.decision is None
            and self.source is None
        )


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ApprovalRevokedEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.APPROVAL_REVOKED] = field(
        default=EventKind.APPROVAL_REVOKED, kw_only=True
    )
    request_id: Identifier
    reason: str = "revoked"


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ApprovalNeededEvent(TransientEvent):
    type: Literal[EventKind.APPROVAL_NEEDED] = field(
        default=EventKind.APPROVAL_NEEDED, kw_only=True
    )
    request_id: str
    call: ToolCall
    reason: str
    human: bool = field(default=False, kw_only=True)
    review: ReviewOutcome | None = field(default=None, kw_only=True)
