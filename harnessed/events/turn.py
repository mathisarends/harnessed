from dataclasses import field
from enum import StrEnum
from typing import Literal, TypeAlias

from pydantic import NonNegativeInt, PositiveInt
from pydantic.dataclasses import dataclass

from harnessed.models import (
    AssistantMessage,
    GenerationSettings,
    ModelUsage,
    OutputSchema,
    ToolCall,
)
from harnessed.models.values import VALUE_CONFIG

from .base import DurableEvent, Identifier, StepNumber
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


@dataclass(frozen=True, config=VALUE_CONFIG)
class TurnLimits:
    """Queued overrides. Turn-start records store the resolved ceilings."""

    max_steps: PositiveInt | None = None
    token_budget: PositiveInt | None = None


@dataclass(frozen=True, config=VALUE_CONFIG)
class TurnStartedEvent(DurableEvent):
    __hash__ = None

    type: Literal[EventKind.TURN_STARTED] = field(default=EventKind.TURN_STARTED, kw_only=True)
    turn_id: Identifier
    input_id: str | None = None
    settings: GenerationSettings = field(default_factory=GenerationSettings)
    output_schema: OutputSchema | None = field(default=None, kw_only=True)
    limits: TurnLimits = field(default_factory=TurnLimits, kw_only=True)
    final_step: FinalStepPolicy = field(default=FinalStepPolicy.NONE, kw_only=True)
    prior_tokens: NonNegativeInt = field(default=0, kw_only=True)


@dataclass(frozen=True, config=VALUE_CONFIG)
class TurnEndedEvent(DurableEvent):
    """Close a turn with its outcome and aggregate provider-reported usage."""

    __hash__ = None

    type: Literal[EventKind.TURN_ENDED] = field(default=EventKind.TURN_ENDED, kw_only=True)
    turn_id: Identifier
    reason: TurnOutcome = TurnOutcome.COMPLETED
    usage: ModelUsage = field(default_factory=lambda: ModelUsage(0), kw_only=True)


@dataclass(frozen=True, config=VALUE_CONFIG)
class StepStartedEvent(DurableEvent):
    __hash__ = None

    type: Literal[EventKind.STEP_STARTED] = field(default=EventKind.STEP_STARTED, kw_only=True)
    turn_id: Identifier
    step: StepNumber


@dataclass(frozen=True, config=VALUE_CONFIG)
class StepActionEvent(DurableEvent):
    """A local loop decision. Its call and result form a pair in model history."""

    __hash__ = None

    type: Literal[EventKind.STEP_ACTION] = field(default=EventKind.STEP_ACTION, kw_only=True)
    call: ToolCall

    @property
    def message(self) -> AssistantMessage:
        return AssistantMessage(tool_calls=(self.call,), id=f"action:{self.call.id}")


@dataclass(frozen=True, config=VALUE_CONFIG)
class StepEndedEvent(DurableEvent):
    __hash__ = None

    type: Literal[EventKind.STEP_ENDED] = field(default=EventKind.STEP_ENDED, kw_only=True)
    turn_id: Identifier
    step: StepNumber
    reason: StepOutcome = StepOutcome.COMPLETED


class Turn:
    StartedEvent: TypeAlias = TurnStartedEvent
    EndedEvent: TypeAlias = TurnEndedEvent


class Step:
    StartedEvent: TypeAlias = StepStartedEvent
    ActionEvent: TypeAlias = StepActionEvent
    EndedEvent: TypeAlias = StepEndedEvent
