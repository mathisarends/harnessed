from harnessed.kernel import MountInfo, ServiceBinding, ServiceDependency, needs
from harnessed.plugin import Plugin
from harnessed.sessions import SessionInspection
from harnessed.tools import ToolAvailability, tool

from .reports import (
    CANDIDATE_LIMIT,
    DETAIL_LIMIT,
    LIST_LIMIT,
    AvailableTool,
    BoundService,
    Dependency,
    DisabledTool,
    MissingToolServices,
    PluginDetails,
    PluginList,
    PluginSummary,
    ServiceList,
    ToolCandidate,
    ToolReport,
    UnboundService,
    UnknownAvailability,
    UnknownMount,
    UnregisteredTool,
)


class Introspection(Plugin):
    inspection = needs(SessionInspection)

    @tool(
        readonly=True,
        description="List retained plugins and their status. Use mount_id with inspect_plugin.",
    )
    async def list_plugins(self) -> PluginList:
        mounts = self.inspection.snapshot().mounts
        plugins = tuple(
            PluginSummary(mount_id=mount.mount_id, name=mount.name, status=mount.status)
            for mount in mounts[:LIST_LIMIT]
        )
        return PluginList(plugins=plugins, truncated=len(mounts) > LIST_LIMIT)

    @tool(
        readonly=True,
        description=(
            "Inspect one mount. Follow candidate IDs for missing needs. Observations are optional."
        ),
    )
    async def inspect_plugin(self, mount_id: str) -> PluginDetails | UnknownMount:
        state = self.inspection.snapshot()
        mount = state.mount(mount_id)
        if mount is None:
            return UnknownMount()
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
        truncated = any(len(field) > DETAIL_LIMIT for field in fields)
        return PluginDetails(
            mount_id=mount.mount_id,
            name=mount.name,
            status=mount.status,
            slot=mount.slot,
            needs=tuple(_dependency(item) for item in mount.needs[:DETAIL_LIMIT]),
            observes=tuple(_dependency(item) for item in mount.observes[:DETAIL_LIMIT]),
            provides=tuple(key.__name__ for key in mount.provides[:DETAIL_LIMIT]),
            published=tuple(key.__name__ for key in mount.published[:DETAIL_LIMIT]),
            declared_tools=declared[:DETAIL_LIMIT],
            registered_tools=registered[:DETAIL_LIMIT],
            hooks=mount.hooks[:DETAIL_LIMIT],
            truncated=truncated,
        )

    @tool(
        readonly=True,
        description="List visible service keys and providers, including inherited bindings.",
    )
    async def list_services(self) -> ServiceList:
        services = self.inspection.snapshot().services
        bindings = tuple(_binding(item) for item in services[:LIST_LIMIT])
        return ServiceList(services=bindings, truncated=len(services) > LIST_LIMIT)

    @tool(
        readonly=True,
        description=(
            "Check tool availability without calling it. Candidates are possible owners only."
        ),
    )
    async def explain_tool(self, name: str) -> ToolReport:
        try:
            info = self.inspection.explain_tool(name)
        except Exception:  # noqa: BLE001 -- Availability readers may raise with sensitive details.
            return UnknownAvailability()
        match info.availability:
            case ToolAvailability.AVAILABLE:
                return AvailableTool(name=info.name, mount_id=info.mount_id)
            case ToolAvailability.DISABLED:
                if info.disabled_reason is None:
                    return UnknownAvailability()
                return DisabledTool(
                    name=info.name, mount_id=info.mount_id, cause=info.disabled_reason
                )
            case ToolAvailability.MISSING_SERVICES:
                missing = info.missing_services
                return MissingToolServices(
                    name=info.name,
                    mount_id=info.mount_id,
                    missing=tuple(key.__name__ for key in missing[:DETAIL_LIMIT]),
                    truncated=len(missing) > DETAIL_LIMIT,
                )
            case ToolAvailability.NOT_REGISTERED:
                candidates = info.candidates
                return UnregisteredTool(
                    name=info.name,
                    candidates=tuple(_candidate(item) for item in candidates[:CANDIDATE_LIMIT]),
                    truncated=len(candidates) > CANDIDATE_LIMIT,
                    cause=None if candidates else "unknown",
                )


def _candidate(mount: MountInfo) -> ToolCandidate:
    missing = mount.missing
    return ToolCandidate(
        mount_id=mount.mount_id,
        name=mount.name,
        status=mount.status,
        missing=tuple(need.key.__name__ for need in missing[:DETAIL_LIMIT]),
        truncated=len(missing) > DETAIL_LIMIT,
    )


def _dependency(item: ServiceDependency) -> Dependency:
    if item.binding is not None:
        return _binding(item.binding)
    return UnboundService(
        key=item.key.__name__,
        candidates=item.candidates[:CANDIDATE_LIMIT],
        truncated=len(item.candidates) > CANDIDATE_LIMIT,
    )


def _binding(binding: ServiceBinding) -> BoundService:
    return BoundService(
        key=binding.key.__name__,
        mount_id=binding.mount_id,
        provider=binding.provider,
        inherited=binding.inherited,
    )
