from collections.abc import Sequence

from harnessed.kernel import MountInfo, ServiceBinding, ServiceDependency, needs
from harnessed.plugin import Plugin
from harnessed.sessions import SessionInspection
from harnessed.tools import ToolAvailability, tool

_LIST_LIMIT = 40
_DETAIL_LIMIT = 12
_CANDIDATE_LIMIT = 4
_LABEL_LIMIT = 80


class Introspection(Plugin):
    """Offer bounded, read-only diagnostics for this session to the model."""

    inspection = needs(SessionInspection)

    @tool(readonly=True)
    async def list_plugins(self) -> dict[str, object]:
        """List retained plugins and their status. Use mount_id with inspect_plugin."""
        mounts = self.inspection.snapshot().mounts
        return {
            "plugins": [_summary(mount) for mount in mounts[:_LIST_LIMIT]],
            "truncated": len(mounts) > _LIST_LIMIT,
        }

    @tool(readonly=True)
    async def inspect_plugin(self, mount_id: str) -> dict[str, object]:
        """Inspect one mount. Follow candidate IDs for missing needs. Observations are optional."""
        state = self.inspection.snapshot()
        mount = state.mount(mount_id)
        if mount is None:
            return {"error": "unknown_mount"}
        declared = state.tools.declared[mount_id]
        registered = tuple(
            name for name, owner in state.tools.registered.items() if owner == mount_id
        )
        fields = (
            mount.needs,
            mount.observes,
            mount.provides,
            mount.published,
            mount.hooks,
            declared,
            registered,
        )
        return {
            **_summary(mount),
            "slot": _label(mount.slot),
            "needs": [_dependency(item) for item in mount.needs[:_DETAIL_LIMIT]],
            "observes": [_dependency(item) for item in mount.observes[:_DETAIL_LIMIT]],
            "provides": [_label(key.__name__) for key in mount.provides[:_DETAIL_LIMIT]],
            "published": [_label(key.__name__) for key in mount.published[:_DETAIL_LIMIT]],
            "declared_tools": _labels(declared),
            "registered_tools": _labels(registered),
            "hooks": _labels(mount.hooks),
            "truncated": any(len(field) > _DETAIL_LIMIT for field in fields),
        }

    @tool(readonly=True)
    async def list_services(self) -> dict[str, object]:
        """List visible service keys and providers, including inherited bindings."""
        services = self.inspection.snapshot().services
        return {
            "services": [_binding(item) for item in services[:_LIST_LIMIT]],
            "truncated": len(services) > _LIST_LIMIT,
        }

    @tool(readonly=True)
    async def explain_tool(self, name: str) -> dict[str, object]:
        """Check tool availability without calling it. Candidates are possible owners only."""
        try:
            tool_info = self.inspection.explain_tool(name)
        except Exception:
            # Application-defined availability readers may raise with sensitive details.
            return {"availability": "unknown", "cause": "unknown"}
        result: dict[str, object] = {
            "name": _label(tool_info.name),
            "availability": tool_info.availability,
            "mount_id": tool_info.mount_id,
        }
        if tool_info.disabled_reason is not None:
            result["cause"] = tool_info.disabled_reason
        if tool_info.missing_services:
            missing = tool_info.missing_services
            result["missing"] = [_label(key.__name__) for key in missing[:_DETAIL_LIMIT]]
            result["truncated"] = len(missing) > _DETAIL_LIMIT
        if tool_info.availability is ToolAvailability.NOT_REGISTERED:
            candidates = tool_info.candidates
            result["candidates"] = [_candidate(item) for item in candidates[:_CANDIDATE_LIMIT]]
            result["truncated"] = len(candidates) > _CANDIDATE_LIMIT
            if not candidates:
                result["cause"] = "unknown"
        return result


def _label(name: str | None) -> str | None:
    if name is None or len(name) <= _LABEL_LIMIT:
        return name
    return name[:_LABEL_LIMIT] + "…"


def _labels(names: Sequence[str]) -> list[str | None]:
    return [_label(name) for name in names[:_DETAIL_LIMIT]]


def _summary(mount: MountInfo) -> dict[str, object]:
    return {"mount_id": mount.mount_id, "name": _label(mount.name), "status": mount.status}


def _candidate(mount: MountInfo) -> dict[str, object]:
    missing = mount.missing
    return {
        **_summary(mount),
        "missing": [_label(need.key.__name__) for need in missing[:_DETAIL_LIMIT]],
        "truncated": len(missing) > _DETAIL_LIMIT,
    }


def _binding(binding: ServiceBinding) -> dict[str, object]:
    return {
        "key": _label(binding.key.__name__),
        "bound": True,
        "mount_id": binding.mount_id,
        "provider": _label(binding.provider),
        "inherited": binding.inherited,
    }


def _dependency(item: ServiceDependency) -> dict[str, object]:
    if item.binding is not None:
        return _binding(item.binding)
    return {
        "key": _label(item.key.__name__),
        "bound": False,
        "mount_id": None,
        "candidates": item.candidates[:_CANDIDATE_LIMIT],
        "truncated": len(item.candidates) > _CANDIDATE_LIMIT,
    }
