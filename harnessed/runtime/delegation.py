from collections.abc import Mapping

from harnessed.children import ChildSessionFactory
from harnessed.children.contracts import ChildLimits
from harnessed.children.execution import ChildParent
from harnessed.children.supervisor import ChildSessionSupervisor
from harnessed.hooks import SessionAborting, SessionClosing
from harnessed.kernel import PluginScope
from harnessed.sessions import SessionContext
from harnessed.sessions.control import SessionControl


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
