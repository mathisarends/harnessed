from dataclasses import field
from enum import StrEnum
from typing import Annotated, Literal, TypeAlias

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

from .base import DurableEvent, Identifier, TransientEvent
from .kinds import EventKind


class ModelRequestOutcome(StrEnum):
    FAILED = "failed"
    CANCELLED = "cancelled"
    CONTEXT_EXCEEDED = "context_exceeded"


@dataclass(frozen=True, config=VALUE_CONFIG)
class ModelRequestedEvent(DurableEvent):
    """Commit one Harnessed model invocation's final request snapshot.

    The request_id correlates its usage and exactly one assistant message or
    request failure. Provider-internal transport retries retain this identity.
    Retry metadata here describes runtime recovery, not provider SDK counters.
    """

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
class ModelRequestFailedEvent(DurableEvent):
    """Close a request without an assistant message; not a turn completion."""

    __hash__ = None

    type: Literal[EventKind.MODEL_REQUEST_FAILED] = field(
        default=EventKind.MODEL_REQUEST_FAILED, kw_only=True
    )
    request_id: Identifier
    outcome: ModelRequestOutcome
    reason: str = ""


@dataclass(frozen=True, config=VALUE_CONFIG)
class ModelUsageRecordedEvent(DurableEvent):
    """Record the usage of one model request with the cost it had when recorded.

    ``model`` names the model that served the request; it is ``None`` in events
    recorded before 0.35.0 and for summarizers that do not report their model.
    """

    __hash__ = None

    type: Literal[EventKind.MODEL_USAGE_RECORDED] = field(
        default=EventKind.MODEL_USAGE_RECORDED, kw_only=True
    )
    usage: ModelUsage
    purpose: UsagePurpose = UsagePurpose.RESPONSE
    request_id: Identifier | None = field(default=None, kw_only=True)
    model: ModelInfo | None = field(default=None, kw_only=True)


@dataclass(frozen=True, config=VALUE_CONFIG)
class ModelCacheMetricsEvent(DurableEvent):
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
    """Start an observed provider attempt or a runtime recovery request.

    retry_kind separates provider attempts from context and output retries;
    their counters have different scopes and must not be combined.
    """

    type: Literal[EventKind.MODEL_ATTEMPT_STARTED] = field(
        default=EventKind.MODEL_ATTEMPT_STARTED, kw_only=True
    )
    request_id: str
    retry_group_id: str
    retry_kind: RetryKind = field(default=RetryKind.PROVIDER, kw_only=True)


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ModelAttemptFinishedEvent(ModelAttemptFinished, TransientEvent):
    """Report an attempt outcome within retry_kind, not the turn's outcome.

    Missing provider telemetry permits a finish with unknown counters and no
    preceding start notification. RETRYING closes this attempt, not its group.
    """

    type: Literal[EventKind.MODEL_ATTEMPT_FINISHED] = field(
        default=EventKind.MODEL_ATTEMPT_FINISHED, kw_only=True
    )
    request_id: str
    retry_group_id: str
    retry_kind: RetryKind = field(default=RetryKind.PROVIDER, kw_only=True)


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ModelRetryScheduledEvent(ModelRetryScheduled, TransientEvent):
    """Plan a successor to the reported attempt without advancing its counters.

    The planned attempt may never start, for example on cancellation in backoff.
    """

    type: Literal[EventKind.MODEL_RETRY_SCHEDULED] = field(
        default=EventKind.MODEL_RETRY_SCHEDULED, kw_only=True
    )
    request_id: str
    retry_group_id: str
    retry_kind: RetryKind = field(default=RetryKind.PROVIDER, kw_only=True)


class Model:
    RequestedEvent: TypeAlias = ModelRequestedEvent
    RequestFailedEvent: TypeAlias = ModelRequestFailedEvent
    UsageRecordedEvent: TypeAlias = ModelUsageRecordedEvent
    CacheMetricsEvent: TypeAlias = ModelCacheMetricsEvent
    AttemptStartedEvent: TypeAlias = ModelAttemptStartedEvent
    AttemptFinishedEvent: TypeAlias = ModelAttemptFinishedEvent
    RetryScheduledEvent: TypeAlias = ModelRetryScheduledEvent
