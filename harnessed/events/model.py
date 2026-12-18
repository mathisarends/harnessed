from dataclasses import field
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import Field
from pydantic.dataclasses import dataclass

from harnessed.models import (
    ModelAttemptFinished,
    ModelAttemptStarted,
    ModelInfo,
    ModelRequest,
    ModelRetryScheduled,
    ModelUsage,
    RetryKind,
)
from harnessed.models.model import UsagePurpose
from harnessed.models.values import VALUE_CONFIG

from .base import Identifier, RecordedEvent, TransientEvent
from .kinds import EventKind


class ModelRequestOutcome(StrEnum):
    FAILED = "failed"
    CANCELLED = "cancelled"
    CONTEXT_EXCEEDED = "context_exceeded"


@dataclass(frozen=True, config=VALUE_CONFIG)
class ModelRequestedEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.MODEL_REQUESTED] = field(
        default=EventKind.MODEL_REQUESTED, kw_only=True
    )
    request: ModelRequest
    model: ModelInfo = field(kw_only=True)
    request_id: Identifier = field(kw_only=True)
    retry_group_id: Identifier | None = field(default=None, kw_only=True)
    retry_kind: RetryKind | None = field(default=None, kw_only=True)
    attempt: Annotated[int, Field(ge=1)] = field(default=1, kw_only=True)
    max_retries: Annotated[int, Field(ge=0)] | None = field(default=None, kw_only=True)


@dataclass(frozen=True, config=VALUE_CONFIG)
class ModelRequestFailedEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.MODEL_REQUEST_FAILED] = field(
        default=EventKind.MODEL_REQUEST_FAILED, kw_only=True
    )
    request_id: Identifier
    outcome: ModelRequestOutcome
    reason: str = ""


@dataclass(frozen=True, config=VALUE_CONFIG)
class ModelUsageRecordedEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.MODEL_USAGE_RECORDED] = field(
        default=EventKind.MODEL_USAGE_RECORDED, kw_only=True
    )
    usage: ModelUsage
    purpose: UsagePurpose = UsagePurpose.RESPONSE
    request_id: Identifier | None = field(default=None, kw_only=True)
    model: ModelInfo | None = field(default=None, kw_only=True)


@dataclass(frozen=True, config=VALUE_CONFIG)
class ModelCacheMetricsEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.MODEL_CACHE_METRICS] = field(
        default=EventKind.MODEL_CACHE_METRICS, kw_only=True
    )
    usage: ModelUsage

    @property
    def hit_rate(self) -> float | None:
        return self.usage.cache_hit_rate


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ModelAttemptStartedEvent(ModelAttemptStarted, TransientEvent):
    type: Literal[EventKind.MODEL_ATTEMPT_STARTED] = field(
        default=EventKind.MODEL_ATTEMPT_STARTED, kw_only=True
    )
    request_id: str
    retry_group_id: str
    retry_kind: RetryKind = field(default=RetryKind.PROVIDER, kw_only=True)


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ModelAttemptFinishedEvent(ModelAttemptFinished, TransientEvent):
    type: Literal[EventKind.MODEL_ATTEMPT_FINISHED] = field(
        default=EventKind.MODEL_ATTEMPT_FINISHED, kw_only=True
    )
    request_id: str
    retry_group_id: str
    retry_kind: RetryKind = field(default=RetryKind.PROVIDER, kw_only=True)


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ModelRetryScheduledEvent(ModelRetryScheduled, TransientEvent):
    type: Literal[EventKind.MODEL_RETRY_SCHEDULED] = field(
        default=EventKind.MODEL_RETRY_SCHEDULED, kw_only=True
    )
    request_id: str
    retry_group_id: str
    retry_kind: RetryKind = field(default=RetryKind.PROVIDER, kw_only=True)
