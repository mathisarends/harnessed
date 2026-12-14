import math
from collections.abc import Mapping

from harnessed.children import ChildSessionFactory
from harnessed.children.contracts import ChildLimits, DelegationRequest
from harnessed.children.execution import ChildParent
from harnessed.children.supervisor import ChildSessionSupervisor
from harnessed.errors import ConfigError
from harnessed.hooks import SessionAborting, SessionClosing
from harnessed.kernel import PluginScope
from harnessed.models import ToolResult
from harnessed.sessions import SessionContext
from harnessed.sessions.control import SessionControl
from harnessed.tools import ToolContext, ToolError


def supervise_children(
    scope: PluginScope,
    agents: Mapping[str, ChildSessionFactory],
    limits: ChildLimits,
    *,
    session: SessionContext,
    control: SessionControl,
) -> ChildSessionSupervisor:
    """Supervise the parent's children and drain all of them on shutdown."""
    supervisor = ChildSessionSupervisor(ChildParent(session, control, scope), agents, limits)
    scope.effect(supervisor.aclose)
    scope.on(SessionAborting, supervisor.aborting)
    scope.on(SessionClosing, supervisor.closing)
    return supervisor


class Delegation:
    """Bind one child agent to the lifetime of a plugin activation.

    Declare needs=(SessionContext,) and construct in setup with the activation
    scope. Call run from an approved tool with its injected context. Each
    run has an isolated child session.
    """

    def __init__(
        self,
        scope: PluginScope,
        target: ChildSessionFactory,
        *,
        name: str,
        max_steps: int = 8,
        timeout_seconds: float = 180.0,
    ) -> None:
        if not name.strip() or not isinstance(target, ChildSessionFactory):
            raise ConfigError("Delegation requires a name and a child session factory")
        limits = _child_limits(max_steps, timeout_seconds)
        self._name = name
        self._session = scope[SessionContext]
        self._supervisor = supervise_children(
            scope, {name: target}, limits, session=self._session, control=scope[SessionControl]
        )

    async def run(self, task: str, *, context: ToolContext, fork: bool = False) -> ToolResult:
        """Return the child's answer for the calling tool's normal review pipeline."""
        if context.log is not self._session.log or not context.log.execution_pending(
            context.call.id
        ):
            raise ToolError("Delegation requires an active tool call in the owning session")
        request = DelegationRequest(
            call_id=context.call.id,
            task=task,
            token_budget=None,
            fork=fork,
            messages=context.messages,
        )
        return await self._supervisor.delegate(self._name, request, include_metadata=False)


def _child_limits(max_steps: int, timeout_seconds: float) -> ChildLimits:
    if type(max_steps) is not int or max_steps < 1:
        raise ConfigError("max_steps must be a positive integer")
    if not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 3600:
        raise ConfigError("timeout_seconds must be positive and at most 3600")
    return ChildLimits(
        max_parallel=1,
        max_calls=None,
        max_depth=1,
        timeout_seconds=timeout_seconds,
        max_steps=max_steps,
        token_budget=None,
    )
