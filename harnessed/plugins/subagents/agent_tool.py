from enum import StrEnum
from typing import Annotated

from pydantic import Field

from harnessed.children.answers import ChildAnswer
from harnessed.children.contracts import ChildSessionFactory, DelegationRequest
from harnessed.children.execution import ChildParent
from harnessed.children.supervisor import ChildAdmission, ChildSessionSupervisor
from harnessed.context import ToolOutputLimit
from harnessed.errors import DeclarationError
from harnessed.kernel import Inject, PluginScope, needs
from harnessed.models import ToolResult
from harnessed.plugin import Plugin, PluginConfig
from harnessed.sessions import SessionContext
from harnessed.sessions.control import SessionControl
from harnessed.tools import ToolContext, ToolRegistry, ToolSpec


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
