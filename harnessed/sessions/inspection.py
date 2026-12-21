from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from harnessed.kernel import MountInfo, Scope, ScopeSnapshot, ServiceKey

if TYPE_CHECKING:
    from harnessed.tools import ToolAvailability, ToolDisabledReason, ToolOwnership, ToolRegistry


@dataclass(frozen=True, slots=True)
class InspectionSnapshot(ScopeSnapshot):
    tools: ToolOwnership


@dataclass(frozen=True, slots=True)
class ToolDiagnostic:
    name: str
    availability: ToolAvailability
    mount_id: str | None
    disabled_reason: ToolDisabledReason | None
    missing_services: tuple[ServiceKey[Any], ...]
    candidates: tuple[MountInfo, ...]


class SessionInspection:
    def __init__(self, scope: Scope, registry: ToolRegistry) -> None:
        self._scope = scope
        self._registry = registry

    def explain_tool(self, name: str) -> ToolDiagnostic:
        tool = self._registry.explain(name, scope=self._scope)
        candidates: tuple[MountInfo, ...] = ()
        if tool.definition is None:
            state = self.snapshot()
            candidates = tuple(
                mount for mount in state.mounts if name in state.tools.declared[mount.mount_id]
            )
        return ToolDiagnostic(
            name=tool.name,
            availability=tool.availability,
            mount_id=tool.mount_id,
            disabled_reason=tool.disabled_reason,
            missing_services=tool.missing_services,
            candidates=candidates,
        )

    def snapshot(self) -> InspectionSnapshot:
        state = self._scope.inspect_plugins()
        tools = self._registry.ownership(state.mounts)
        return InspectionSnapshot(state.mounts, state.services, tools)
