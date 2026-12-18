from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Self

from harnessed.approvals.hooks import RequestApproval
from harnessed.context.compaction import DeferCompaction
from harnessed.context.compaction_notes import PrepareCompaction
from harnessed.events import TurnOutcome, UserMessageEvent
from harnessed.events.turn import FinalStepPolicy
from harnessed.kernel import Bail, Next, Priority, Waterfall
from harnessed.models import Message, Model, ModelRequest, ModelStream, OutputSchema, Role
from harnessed.models.hooks import PriceUsage
from harnessed.sessions import SessionContext, TurnStart
from harnessed.sessions.hooks import SessionAborting, SessionClosing, SessionOpened
from harnessed.tools.hooks import Denial, ExecuteTool, ReviewToolResult, ToolPolicy


@dataclass(frozen=True)
class StepDecision:
    messages: tuple[Message, ...] = ()
    accepted: bool = True

    @classmethod
    def reject(cls) -> Self:
        return cls(accepted=False)


@dataclass(frozen=True)
class StepBudget:
    turn_id: str
    step: int
    max_steps: int
    final_step: FinalStepPolicy = FinalStepPolicy.NONE

    @classmethod
    def for_step(cls, start: TurnStart, step: int) -> Self | None:
        limit = start.limits.max_steps
        if limit is None:
            return None
        return cls(start.turn_id, step, limit, start.final_step)

    @property
    def remaining_steps(self) -> int:
        return max(0, self.max_steps - self.step + 1)

    @property
    def is_last_step(self) -> bool:
        return self.remaining_steps == 1

    @property
    def is_final_step(self) -> bool:
        return self.final_step is FinalStepPolicy.SUMMARIZE and self.step == self.max_steps

    @property
    def last_tool_step(self) -> int:
        if self.final_step is FinalStepPolicy.SUMMARIZE:
            return self.max_steps - 1
        return self.max_steps


@dataclass(frozen=True)
class BeforeNextStep(Bail[TurnOutcome]):
    session: SessionContext
    step: int
    budget: StepBudget | None


@dataclass(frozen=True)
class PreStep(Waterfall[StepDecision]):
    session: SessionContext
    messages: tuple[Message, ...]
    step: int
    budget: StepBudget | None = None

    @property
    def latest_user_text(self) -> str:
        for message in reversed(self.messages):
            if message.role == Role.USER:
                return message.text
        event = self.session.log.last(UserMessageEvent)
        if event is not None:
            return event.message.text
        turn = self.session.log.open_turn
        return turn.latest_user_text if turn is not None else ""


@dataclass(frozen=True)
class PrepareRequest(Waterfall[ModelRequest]):
    session: SessionContext
    request: ModelRequest
    step: int
    budget: StepBudget | None = None


class OutputDecision(StrEnum):
    ENFORCE = "enforce"
    DEFER = "defer"


@dataclass(frozen=True)
class PrepareOutput(Waterfall[OutputDecision]):
    session: SessionContext
    request: ModelRequest
    schema: OutputSchema | None


@dataclass(frozen=True)
class StreamModel(Waterfall[AbstractAsyncContextManager[ModelStream]]):
    session: SessionContext
    request: ModelRequest
    model: Model
    request_id: str = field(kw_only=True)


@dataclass(frozen=True)
class TurnStopping(Bail[bool]):
    session: SessionContext


__all__ = [
    "BeforeNextStep",
    "DeferCompaction",
    "Denial",
    "ExecuteTool",
    "Next",
    "OutputDecision",
    "PreStep",
    "PrepareCompaction",
    "PrepareOutput",
    "PrepareRequest",
    "PriceUsage",
    "Priority",
    "RequestApproval",
    "ReviewToolResult",
    "SessionAborting",
    "SessionClosing",
    "SessionOpened",
    "StepBudget",
    "StepDecision",
    "StreamModel",
    "ToolPolicy",
    "TurnStopping",
]
