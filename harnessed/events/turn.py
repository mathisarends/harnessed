from dataclasses import field
from enum import StrEnum
from typing import Annotated, ClassVar, Literal

from pydantic import Field, NonNegativeInt, PositiveInt
from pydantic.dataclasses import dataclass

from harnessed.errors import RecordError
from harnessed.models import (
    VALUE_CONFIG,
    AssistantMessage,
    GenerationSettings,
    ModelUsage,
    OutputSchema,
    StopReason,
)

from .base import Identifier, RecordedEvent, StepNumber
from .kinds import EventKind


class FinalStepPolicy(StrEnum):
    NONE = "none"
    SUMMARIZE = "summarize"


class TurnOutcome(StrEnum):
    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    STOPPED = "stopped"
    MAX_STEPS = "max_steps"
    TOKEN_BUDGET = "token_budget"
    TIMEOUT = "timeout"
    REJECTED = "rejected"
    ABORTED = "aborted"
    DISCARDED = "discarded"


class StepOutcome(StrEnum):
    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    ABORTED = "aborted"
    CONTEXT_LIMIT = "context_limit"


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class TurnLimits:
    max_steps: PositiveInt | None = None
    token_budget: PositiveInt | None = None
    timeout_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class TurnStartedEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.TURN_STARTED] = field(default=EventKind.TURN_STARTED, kw_only=True)
    turn_id: Identifier
    input_id: str | None = None
    settings: GenerationSettings = field(default_factory=GenerationSettings)
    output_schema: OutputSchema | None = field(default=None, kw_only=True)
    limits: TurnLimits = field(default_factory=TurnLimits, kw_only=True)
    final_step: FinalStepPolicy = field(default=FinalStepPolicy.NONE, kw_only=True)
    prior_tokens: NonNegativeInt = field(default=0, kw_only=True)


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class TurnEndedEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.TURN_ENDED] = field(default=EventKind.TURN_ENDED, kw_only=True)
    turn_id: Identifier
    reason: TurnOutcome = TurnOutcome.COMPLETED
    usage: ModelUsage = field(default_factory=lambda: ModelUsage(0), kw_only=True)


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class StepStartedEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.STEP_STARTED] = field(default=EventKind.STEP_STARTED, kw_only=True)
    turn_id: Identifier
    step: StepNumber


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class StepToolsSelectedEvent(RecordedEvent):
    __hash__ = None
    type: Literal[EventKind.STEP_TOOLS_SELECTED] = field(
        default=EventKind.STEP_TOOLS_SELECTED, kw_only=True
    )
    message: AssistantMessage
    stop_reason: ClassVar[StopReason] = StopReason.TOOL_CALLS
    interrupted: ClassVar[bool] = False

    def __post_init__(self) -> None:
        if not self.message.tool_calls or self.message.content or self.message.reasoning:
            raise RecordError("A local decision requires a tool-only message")


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class StepEndedEvent(RecordedEvent):
    __hash__ = None

    type: Literal[EventKind.STEP_ENDED] = field(default=EventKind.STEP_ENDED, kw_only=True)
    turn_id: Identifier
    step: StepNumber
    reason: StepOutcome = StepOutcome.COMPLETED
