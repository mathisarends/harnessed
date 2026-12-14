from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Protocol, Self, runtime_checkable

from harnessed.approvals.responders import Approver
from harnessed.events import Subagent
from harnessed.sessions import SessionState, SessionStore
from harnessed.sessions.budgets import TokenLedger

if TYPE_CHECKING:
    from harnessed.kernel import Scope
    from harnessed.models import Message, ModelUsage, UserMessage
    from harnessed.output.result import RunResult
    from harnessed.sessions import ChildSession
    from harnessed.sessions.inbox import SessionInbox
    from harnessed.sessions.log import SessionLog


class ChildStatusReporter(Protocol):
    async def answer(self, request_id: str, text: str) -> None:
        """Acknowledge one pending request without completing the child's task."""
        ...


@dataclass(frozen=True)
class ChildLimits:
    max_parallel: int
    max_calls: int | None
    max_depth: int
    timeout_seconds: float
    max_steps: int
    token_budget: int | None

    def for_run(self, token_budget: int | None) -> Self:
        """A coordinator can only tighten the configured budget for one child turn."""
        if token_budget is None or (
            self.token_budget is not None and token_budget >= self.token_budget
        ):
            return self
        return replace(self, token_budget=token_budget)


@dataclass(frozen=True, kw_only=True)
class DelegationRequest:
    """Run arguments as supplied by the coordinator, before applying plugin limits."""

    call_id: str
    task: str
    token_budget: int | None
    fork: bool = False
    messages: tuple[Message, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "messages", tuple(self.messages))


@dataclass(frozen=True)
class ChildSessionRequest:
    """Application boundary for opening an isolated, parent-owned session.

    ``store`` is the parent's session store, so one application store receives
    the commits of a whole delegation tree under the parent's
    ``commit_timeout_seconds``. Seed a fork from ``state``. For ``resume``, open
    the existing child from the store or supplied state and verify its parent link.
    """

    session_id: str
    link: Subagent.LinkedEvent
    approver: Approver
    reporter: ChildStatusReporter | None = None
    store: SessionStore | None = None
    commit_timeout_seconds: float | None = None
    state: SessionState | None = None
    resume: bool = False
    parent_budget: TokenLedger | None = None
    parallelism: int = 1


class ChildRunHandle(Protocol):
    """The completion handle of one run submitted to a child session."""

    @property
    def id(self) -> str:
        """The input ID that identifies this run in the child's inbox."""
        ...

    async def result(self) -> RunResult[None]:
        """Wait for the run to finish and return its result."""
        ...


class ChildRuntime(Protocol):
    """The parts of an open child session that its supervision drives."""

    @property
    def scope(self) -> Scope:
        """The child's own scope, where supervision observes appended events."""
        ...

    @property
    def log(self) -> SessionLog:
        """The child's session log."""
        ...

    @property
    def inbox(self) -> SessionInbox:
        """The child's inbox, which receives steering messages during a run."""
        ...

    @property
    def usage(self) -> ModelUsage:
        """The child's own recorded model usage."""
        ...

    @property
    def children(self) -> tuple[ChildSession, ...]:
        """The child's own children, whose runs count toward its usage."""
        ...

    async def submit(
        self,
        content: str | UserMessage,
        *,
        max_steps: int | None = None,
        token_budget: int | None = None,
    ) -> ChildRunHandle:
        """Queue one run of the child and return its completion handle."""
        ...

    async def abort(self) -> None:
        """Cancel current activity, repair the child's log and return to idle."""
        ...


@runtime_checkable
class ChildSessionFactory(Protocol):
    def child_session(
        self, request: ChildSessionRequest
    ) -> AbstractAsyncContextManager[ChildRuntime]:
        """Own the requested child runtime for one run, honoring its state and origin."""
        ...
