from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated

from pydantic import Field, PositiveInt

from harnessed.children.contracts import ChildLimits, ChildSessionFactory, DelegationRequest
from harnessed.children.execution import ChildParent
from harnessed.children.supervisor import ChildSessionSupervisor
from harnessed.hooks import SessionAborting, SessionClosing
from harnessed.kernel import Inject, PluginScope, needs
from harnessed.models import ToolResult
from harnessed.plugin import Plugin, PluginConfig
from harnessed.runtime.harness import Harness
from harnessed.runtime.host import AgentBinder
from harnessed.sessions import SessionContext
from harnessed.sessions.control import SessionControl
from harnessed.tools import ToolContext, tool


class SubagentAction(StrEnum):
    """Stable approval keys for the built-in subagents tools."""

    DELEGATE = "delegate"
    SPAWN = "spawn"
    FOLLOWUP = "followup"
    STATUS = "status"
    SEND = "send"
    WAIT = "wait"
    CANCEL = "cancel"


class SubagentsConfig(PluginConfig):
    max_parallel: Annotated[int, Field(ge=1)] = 3
    max_calls: Annotated[int, Field(ge=1)] = 16
    max_depth: Annotated[int, Field(ge=1)] = 1
    timeout_seconds: Annotated[float, Field(gt=0, le=3600)] = 180.0
    max_steps: Annotated[int, Field(ge=1)] = 8
    token_budget: PositiveInt | None = None


_DEFAULTS = SubagentsConfig()


class Subagents(Plugin[SubagentsConfig]):
    """Delegate explicit tasks to configured agents in isolated child sessions."""

    session = needs(SessionContext)
    control = needs(SessionControl)

    def __init__(
        self,
        agents: Mapping[str, ChildSessionFactory],
        *,
        max_parallel: int = _DEFAULTS.max_parallel,
        max_calls: int = _DEFAULTS.max_calls,
        max_depth: int = _DEFAULTS.max_depth,
        timeout_seconds: float = _DEFAULTS.timeout_seconds,
        max_steps: int = _DEFAULTS.max_steps,
        token_budget: int | None = _DEFAULTS.token_budget,
    ) -> None:
        super().__init__(
            config=SubagentsConfig(
                max_parallel=max_parallel,
                max_calls=max_calls,
                max_depth=max_depth,
                timeout_seconds=timeout_seconds,
                max_steps=max_steps,
                token_budget=token_budget,
            )
        )
        if not agents or any(not isinstance(name, str) or not name.strip() for name in agents):
            raise ValueError("Subagents requires nonempty agent names")
        if any(not isinstance(agent, ChildSessionFactory) for agent in agents.values()):
            raise TypeError("Subagents requires ChildSessionFactory implementations such as Agent")
        self.agents = MappingProxyType(dict(agents))

    def instructions(self) -> str:
        return (
            "Use spawn(agent, task) to start a specialist and continue working. "
            "Use status(child_id, timeout_seconds) to ask it for a fresh report, "
            "send(child_id, message) to steer it, wait(child_id, timeout_seconds) for its result, "
            "and cancel(child_id) to stop it. "
            "Use delegate(agent, task) when you want to wait until completion immediately. "
            "Spawned tasks send completion notifications to your inbox. "
            "Set fork=true on spawn or delegate to copy the conversation. "
            "Use followup(child_id, task) after completion and "
            "wait(child_id, run_id=run_id) for that answer. "
            "On spawn, delegate or followup, set token_budget to limit input plus output "
            "tokens for that run. The configured limit still applies. "
            f"Available agents: {', '.join(self.agents)}."
        )

    async def setup(self, scope: PluginScope) -> None:
        limits = ChildLimits(
            self.config.max_parallel,
            self.config.max_calls,
            self.config.max_depth,
            self.config.timeout_seconds,
            self.config.max_steps,
            self.config.token_budget,
        )
        binder = scope.get(AgentBinder)
        agents = dict(self.agents)
        if binder is not None:
            for name, agent in self.agents.items():
                if (
                    isinstance(agent, Harness)
                    and type(agent).child_session is Harness.child_session
                ):
                    agents[name] = binder.bind(agent)
        self._supervisor = ChildSessionSupervisor(
            ChildParent(self.session, self.control, scope), agents, limits
        )
        scope.effect(self._supervisor.aclose)
        scope.on(SessionAborting, self._supervisor.aborting)
        scope.on(SessionClosing, self._supervisor.closing)

    @tool(action=SubagentAction.DELEGATE, timeout_seconds=3600.0, parallel=True)
    async def delegate(
        self,
        agent: str,
        task: str,
        *,
        fork: bool = False,
        token_budget: PositiveInt | None = None,
        context: Inject[ToolContext],
    ) -> ToolResult:
        """Wait for the result. Set fork to include the parent conversation at this call."""
        request = DelegationRequest(
            call_id=context.call.id, task=task, fork=fork, token_budget=token_budget
        )
        return await self._supervisor.delegate(agent, request)

    @tool(action=SubagentAction.SPAWN, parallel=True)
    async def spawn(
        self,
        agent: str,
        task: str,
        *,
        fork: bool = False,
        token_budget: PositiveInt | None = None,
        context: Inject[ToolContext],
    ) -> ToolResult:
        """Return child_id and run_id. Set fork to include the parent conversation at this call."""
        request = DelegationRequest(
            call_id=context.call.id, task=task, fork=fork, token_budget=token_budget
        )
        return await self._supervisor.spawn(agent, request)

    @tool(action=SubagentAction.FOLLOWUP, parallel=True)
    async def followup(
        self,
        child_id: str,
        task: str,
        *,
        token_budget: PositiveInt | None = None,
        context: Inject[ToolContext],
    ) -> ToolResult:
        """Start another run in a finished child's conversation and return both IDs."""
        request = DelegationRequest(call_id=context.call.id, task=task, token_budget=token_budget)
        return await self._supervisor.followup(child_id, request)

    @tool(action=SubagentAction.STATUS, timeout_seconds=3600.0, parallel=True, readonly=True)
    async def status(self, child_id: str, timeout_seconds: float = 10.0) -> ToolResult:
        """Ask the child for a fresh report; timeout returns pending without cancelling it."""
        return await self._supervisor.status(child_id, timeout_seconds)

    @tool(action=SubagentAction.SEND, parallel=True)
    async def send(
        self, child_id: str, message: Annotated[str, Field(min_length=1, max_length=32768)]
    ) -> ToolResult:
        """Deliver additional guidance at the child's next step without starting a new task."""
        return await self._supervisor.send(child_id, message)

    @tool(action=SubagentAction.WAIT, timeout_seconds=3600.0, parallel=True, readonly=True)
    async def wait(
        self, child_id: str, timeout_seconds: float = 30.0, *, run_id: str | None = None
    ) -> ToolResult:
        """Wait for the named run, or the initial run when run_id is omitted."""
        return await self._supervisor.wait(child_id, timeout_seconds, run_id=run_id)

    @tool(action=SubagentAction.CANCEL, timeout_seconds=3600.0, parallel=True)
    async def cancel(self, child_id: str) -> ToolResult:
        """Cancel a child and wait until its driver and plugin resources are drained."""
        return await self._supervisor.cancel(child_id)
