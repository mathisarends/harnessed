"""Hook points of the agent loop, and the public catalog of every hook point.

Sessions, tools, models, approvals and compaction define their own hook points
beside their types; this module re-exports them.
"""

from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Self

from harnessed.approvals.hooks import RequestApproval
from harnessed.children.hooks import PrepareDelegation, ResolveDelegation
from harnessed.context.compaction import DeferCompaction
from harnessed.context.compaction_notes import PrepareCompaction
from harnessed.events import Message as MessageEvents
from harnessed.events import Turn, TurnOutcome
from harnessed.events.turn import FinalStepPolicy
from harnessed.kernel import Bail, Next, Priority, Waterfall
from harnessed.models import Message, Model, ModelRequest, ModelStream, OutputSchema, Role
from harnessed.models.hooks import PriceUsage
from harnessed.sessions import SessionContext
from harnessed.sessions.hooks import SessionAborting, SessionClosing, SessionOpened
from harnessed.tools.hooks import Denial, ExecuteTool, ReviewToolResult, ToolPolicy


@dataclass(frozen=True)
class StepDecision:
    messages: tuple[Message, ...] = ()
    accepted: bool = True

    @classmethod
    def reject(cls) -> Self:
        """End this turn and permanently remove its pending step inputs."""
        return cls(accepted=False)


@dataclass(frozen=True)
class StepBudget:
    """Where the current step stands within its turn's step allowance.

    ``max_steps`` is the effective limit of the turn. Under
    ``FinalStepPolicy.SUMMARIZE`` the last step is reserved for a text summary
    without tool execution, so the last step that can run tools comes one step earlier.
    """

    turn_id: str
    step: int
    max_steps: int
    final_step: FinalStepPolicy = FinalStepPolicy.NONE

    @classmethod
    def for_step(cls, start: Turn.StartedEvent, step: int) -> Self | None:
        """Read the recorded allowance, including when a turn resumes."""
        limit = start.limits.max_steps
        if limit is None:
            return None
        return cls(start.turn_id, step, limit, start.final_step)

    @property
    def remaining_steps(self) -> int:
        """Remaining step allowance, including the current step."""
        return max(0, self.max_steps - self.step + 1)

    @property
    def is_last_step(self) -> bool:
        """Whether no further step follows this one."""
        return self.remaining_steps == 1

    @property
    def is_final_step(self) -> bool:
        """Whether this is the reserved summary step, which blocks tool execution."""
        return self.final_step is FinalStepPolicy.SUMMARIZE and self.step == self.max_steps

    @property
    def last_tool_step(self) -> int:
        """The last step of this turn that can run tools."""
        if self.final_step is FinalStepPolicy.SUMMARIZE:
            return self.max_steps - 1
        return self.max_steps


@dataclass(frozen=True)
class BeforeNextStep(Bail[TurnOutcome]):
    """Return an outcome to end a started turn before another step runs."""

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
        event = self.session.log.last(MessageEvents.UserEvent)
        return event.message.text if event is not None else ""


@dataclass(frozen=True)
class PrepareRequest(Waterfall[ModelRequest]):
    """Transform an assembled request before output constraints and token checks.

    Compose with the request returned by next_(); request is the original input
    to this hook chain, rather than another hook's returned value.
    """

    session: SessionContext
    request: ModelRequest
    step: int
    budget: StepBudget | None = None


class OutputDecision(StrEnum):
    ENFORCE = "enforce"
    DEFER = "defer"


@dataclass(frozen=True)
class PrepareOutput(Waterfall[OutputDecision]):
    """Decide whether this step enforces the turn's declared output contract.

    Dispatched after PrepareRequest and before native output preparation, token
    checks and model dispatch. DEFER permits ordinary text without consuming
    output correction attempts. The declared turn contract remains unchanged.
    Reserved final-summary steps bypass this hook and remain unstructured.
    """

    session: SessionContext
    request: ModelRequest
    schema: OutputSchema | None


@dataclass(frozen=True)
class StreamModel(Waterfall[AbstractAsyncContextManager[ModelStream]]):
    """Wrap or replace one agent-loop stream after request admission and resolution.

    Return an unentered context manager; the runtime owns entry, consumption and
    exit. next_() returns the downstream manager, defaulting to model.stream(request).
    Place @hook(StreamModel) above @asynccontextmanager for a Model.stream-style
    method that yields the stream directly.
    The request contains resolved assets and effective settings. Request transforms
    belong in PrepareRequest so audit, output constraints and budgets see them.
    Standalone model calls and compaction requests do not dispatch this hook.
    """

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
    "PrepareDelegation",
    "PrepareOutput",
    "PrepareRequest",
    "PriceUsage",
    "Priority",
    "RequestApproval",
    "ResolveDelegation",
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
