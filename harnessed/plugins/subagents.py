from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated

from pydantic import Field, PositiveInt

from harnessed.children.answers import ChildAnswer
from harnessed.children.contracts import ChildLimits, ChildSessionFactory, DelegationRequest
from harnessed.children.execution import ChildParent
from harnessed.children.supervisor import ChildAdmission, ChildSessionSupervisor
from harnessed.context import ToolOutputLimit
from harnessed.errors import ConfigError, DeclarationError
from harnessed.kernel import Inject, PluginScope, needs
from harnessed.models import ToolResult
from harnessed.plugin import Plugin, PluginConfig
from harnessed.sessions import SessionContext
from harnessed.sessions.control import SessionControl
from harnessed.tools import ToolContext, ToolRegistry, ToolSpec, tool


class AgentToolConfig(PluginConfig):
    name: Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]+$")]


class AgentTool(Plugin[AgentToolConfig]):
    registry = needs(ToolRegistry)
    session = needs(SessionContext)
    control = needs(SessionControl)
    admission = needs(ChildAdmission)

    def __init__(
        self,
        agent: ChildSessionFactory,
        *,
        name: str,
        description: str = "",
        output: type | None = None,
        action: StrEnum | None = None,
    ) -> None:
        if not isinstance(agent, ChildSessionFactory):
            raise DeclarationError("AgentTool requires a ChildSessionFactory such as Agent")
        super().__init__(name=f"agent_tool:{name}", config=AgentToolConfig(name=name))
        self._agent = agent
        self._answer = ChildAnswer(output)
        self._spec = ToolSpec(
            name=name,
            description=description,
            action=action,
            parallel=True,
            timeout_seconds=3600.0,
            deferred=False,
        )

    async def setup(self, scope: PluginScope) -> None:
        self._supervisor = ChildSessionSupervisor(
            ChildParent(self.session, self.control, scope),
            {self.config.name: self._agent},
            self.admission,
            answer=self._answer,
        )
        self.registry.register(self._invoke, spec=self._spec, owner=scope)

    async def _invoke(
        self, task: str, *, context: Inject[ToolContext], limit: Inject[ToolOutputLimit]
    ) -> ToolResult:
        request = DelegationRequest(call_id=context.call.id, task=task, token_budget=None)
        result = await self._supervisor.delegate(self.config.name, request)
        if (
            self._answer.output is not None
            and not result.is_error
            and len(result.text) > limit.max_chars
        ):
            return ToolResult.error("Structured answer exceeds the tool output limit")
        return result


class SubagentAction(StrEnum):
    DELEGATE = "delegate"
    SPAWN = "spawn"
    FOLLOWUP = "followup"
    STATUS = "status"
    SEND = "send"
    WAIT = "wait"
    CANCEL = "cancel"


_DEFAULTS = ChildLimits()


class SubagentsConfig(PluginConfig):
    max_parallel: Annotated[int, Field(ge=1)] = _DEFAULTS.max_parallel
    max_calls: Annotated[int, Field(ge=1)] = _DEFAULTS.max_calls
    max_depth: Annotated[int, Field(ge=1)] = _DEFAULTS.max_depth
    timeout_seconds: Annotated[float, Field(gt=0, le=3600)] = _DEFAULTS.timeout_seconds
    max_steps: Annotated[int, Field(ge=1)] = _DEFAULTS.max_steps
    token_budget: PositiveInt | None = _DEFAULTS.token_budget


def _checked_agents(
    agents: Mapping[str, ChildSessionFactory],
) -> Mapping[str, ChildSessionFactory]:
    if not agents or any(not isinstance(name, str) or not name.strip() for name in agents):
        raise ConfigError("Subagents requires nonempty agent names")
    if any(not isinstance(agent, ChildSessionFactory) for agent in agents.values()):
        raise DeclarationError(
            "Subagents requires ChildSessionFactory implementations such as Agent"
        )
    return MappingProxyType(dict(agents))


class Subagents(Plugin[SubagentsConfig]):
    session = needs(SessionContext)
    control = needs(SessionControl)
    admission = needs(ChildAdmission)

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
        self.agents = _checked_agents(agents)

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
        await self.admission.configure(scope, limits)
        self._supervisor = ChildSessionSupervisor(
            ChildParent(self.session, self.control, scope), self.agents, self.admission
        )

    @tool(
        deferred=False,
        action=SubagentAction.DELEGATE,
        timeout_seconds=3600.0,
        parallel=True,
        description=(
            "Wait for the result. Set fork to include the parent conversation at this call."
        ),
    )
    async def delegate(
        self,
        agent: str,
        task: str,
        *,
        fork: bool = False,
        token_budget: PositiveInt | None = None,
        context: Inject[ToolContext],
    ) -> ToolResult:
        request = DelegationRequest(
            call_id=context.call.id, task=task, fork=fork, token_budget=token_budget
        )
        return await self._supervisor.delegate(agent, request)

    @tool(
        deferred=False,
        action=SubagentAction.SPAWN,
        parallel=True,
        description=(
            "Return child_id and run_id. Set fork to include the parent conversation at this call."
        ),
    )
    async def spawn(
        self,
        agent: str,
        task: str,
        *,
        fork: bool = False,
        token_budget: PositiveInt | None = None,
        context: Inject[ToolContext],
    ) -> ToolResult:
        request = DelegationRequest(
            call_id=context.call.id, task=task, fork=fork, token_budget=token_budget
        )
        return await self._supervisor.spawn(agent, request)

    @tool(
        deferred=False,
        action=SubagentAction.FOLLOWUP,
        parallel=True,
        description="Start another run in a finished child's conversation and return both IDs.",
    )
    async def followup(
        self,
        child_id: str,
        task: str,
        *,
        token_budget: PositiveInt | None = None,
        context: Inject[ToolContext],
    ) -> ToolResult:
        request = DelegationRequest(call_id=context.call.id, task=task, token_budget=token_budget)
        return await self._supervisor.followup(child_id, request)

    @tool(
        deferred=False,
        action=SubagentAction.STATUS,
        timeout_seconds=3600.0,
        parallel=True,
        readonly=True,
        description=(
            "Ask the child for a fresh report; timeout returns pending without cancelling it."
        ),
    )
    async def status(self, child_id: str, timeout_seconds: float = 10.0) -> ToolResult:
        return await self._supervisor.status(child_id, timeout_seconds)

    @tool(
        deferred=False,
        action=SubagentAction.SEND,
        parallel=True,
        description=(
            "Deliver additional guidance at the child's next step without starting a new task."
        ),
    )
    async def send(
        self, child_id: str, message: Annotated[str, Field(min_length=1, max_length=32768)]
    ) -> ToolResult:
        return await self._supervisor.send(child_id, message)

    @tool(
        deferred=False,
        action=SubagentAction.WAIT,
        timeout_seconds=3600.0,
        parallel=True,
        readonly=True,
        description="Wait for the named run, or the initial run when run_id is omitted.",
    )
    async def wait(
        self, child_id: str, timeout_seconds: float = 30.0, *, run_id: str | None = None
    ) -> ToolResult:
        return await self._supervisor.wait(child_id, timeout_seconds, run_id=run_id)

    @tool(
        deferred=False,
        action=SubagentAction.CANCEL,
        timeout_seconds=3600.0,
        parallel=True,
        description="Cancel a child and wait until its driver and plugin resources are drained.",
    )
    async def cancel(self, child_id: str) -> ToolResult:
        return await self._supervisor.cancel(child_id)
