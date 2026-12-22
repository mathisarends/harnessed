from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

from harnessed.kernel import MountInfo, PluginStatus, ServiceBinding, ServiceDependency, needs
from harnessed.models import VALUE_CONFIG
from harnessed.plugin import Plugin
from harnessed.sessions import SessionInspection
from harnessed.tools import ToolAvailability, ToolDisabledReason, tool

_LIST_LIMIT = 40
_DETAIL_LIMIT = 12
_CANDIDATE_LIMIT = 4
_LABEL_LIMIT = 80


def _label(name: str) -> str:
    if len(name) <= _LABEL_LIMIT:
        return name
    return name[:_LABEL_LIMIT] + "…"


type _Label = Annotated[str, AfterValidator(_label)]
type _Details[T] = Annotated[tuple[T, ...], Field(max_length=_DETAIL_LIMIT)]


class _Result(BaseModel, frozen=True):
    model_config = VALUE_CONFIG


class PluginSummary(_Result):
    mount_id: str
    name: _Label
    status: PluginStatus


class PluginList(_Result):
    plugins: tuple[PluginSummary, ...] = Field(max_length=_LIST_LIMIT)
    truncated: bool


class ServiceKind(StrEnum):
    BOUND = "bound"
    UNBOUND = "unbound"


class BoundService(_Result):
    key: _Label
    type: Literal[ServiceKind.BOUND] = ServiceKind.BOUND
    mount_id: str | None
    provider: _Label | None
    inherited: bool


class UnboundService(_Result):
    key: _Label
    type: Literal[ServiceKind.UNBOUND] = ServiceKind.UNBOUND
    mount_id: None = None
    candidates: tuple[str, ...] = Field(max_length=_CANDIDATE_LIMIT)
    truncated: bool


type _Dependency = Annotated[BoundService | UnboundService, Field(discriminator="type")]


class ServiceList(_Result):
    services: tuple[BoundService, ...] = Field(max_length=_LIST_LIMIT)
    truncated: bool


class PluginDetails(PluginSummary):
    slot: _Label | None
    needs: _Details[_Dependency]
    observes: _Details[_Dependency]
    provides: _Details[_Label]
    published: _Details[_Label]
    declared_tools: _Details[_Label]
    registered_tools: _Details[_Label]
    hooks: _Details[_Label]
    truncated: bool


class UnknownMount(_Result):
    error: Literal["unknown_mount"] = "unknown_mount"


class ToolCandidate(PluginSummary):
    missing: _Details[_Label]
    truncated: bool


class AvailableTool(_Result):
    name: _Label
    availability: Literal[ToolAvailability.AVAILABLE] = ToolAvailability.AVAILABLE
    mount_id: str | None


class DisabledTool(_Result):
    name: _Label
    availability: Literal[ToolAvailability.DISABLED] = ToolAvailability.DISABLED
    mount_id: str | None
    cause: ToolDisabledReason


class MissingToolServices(_Result):
    name: _Label
    availability: Literal[ToolAvailability.MISSING_SERVICES] = ToolAvailability.MISSING_SERVICES
    mount_id: str | None
    missing: _Details[_Label]
    truncated: bool


class UnregisteredTool(_Result):
    name: _Label
    availability: Literal[ToolAvailability.NOT_REGISTERED] = ToolAvailability.NOT_REGISTERED
    mount_id: None = None
    candidates: tuple[ToolCandidate, ...] = Field(max_length=_CANDIDATE_LIMIT)
    truncated: bool
    cause: Literal["unknown"] | None = Field(default=None, exclude_if=lambda value: value is None)


class UnknownAvailability(_Result):
    availability: Literal["unknown"] = "unknown"
    cause: Literal["unknown"] = "unknown"


# smelt: ignore-next[pydantic/discriminator-name-convention] -- Documented public result field.
type ToolReport = Annotated[
    AvailableTool | DisabledTool | MissingToolServices | UnregisteredTool | UnknownAvailability,
    Field(discriminator="availability"),
]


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
            for mount in mounts[:_LIST_LIMIT]
        )
        return PluginList(plugins=plugins, truncated=len(mounts) > _LIST_LIMIT)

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
        truncated = any(len(field) > _DETAIL_LIMIT for field in fields)
        return PluginDetails(
            mount_id=mount.mount_id,
            name=mount.name,
            status=mount.status,
            slot=mount.slot,
            needs=tuple(_dependency(item) for item in mount.needs[:_DETAIL_LIMIT]),
            observes=tuple(_dependency(item) for item in mount.observes[:_DETAIL_LIMIT]),
            provides=tuple(key.__name__ for key in mount.provides[:_DETAIL_LIMIT]),
            published=tuple(key.__name__ for key in mount.published[:_DETAIL_LIMIT]),
            declared_tools=declared[:_DETAIL_LIMIT],
            registered_tools=registered[:_DETAIL_LIMIT],
            hooks=mount.hooks[:_DETAIL_LIMIT],
            truncated=truncated,
        )

    @tool(
        readonly=True,
        description="List visible service keys and providers, including inherited bindings.",
    )
    async def list_services(self) -> ServiceList:
        services = self.inspection.snapshot().services
        bindings = tuple(_binding(item) for item in services[:_LIST_LIMIT])
        return ServiceList(services=bindings, truncated=len(services) > _LIST_LIMIT)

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
                    missing=tuple(key.__name__ for key in missing[:_DETAIL_LIMIT]),
                    truncated=len(missing) > _DETAIL_LIMIT,
                )
            case ToolAvailability.NOT_REGISTERED:
                candidates = info.candidates
                return UnregisteredTool(
                    name=info.name,
                    candidates=tuple(_candidate(item) for item in candidates[:_CANDIDATE_LIMIT]),
                    truncated=len(candidates) > _CANDIDATE_LIMIT,
                    cause=None if candidates else "unknown",
                )


def _candidate(mount: MountInfo) -> ToolCandidate:
    missing = mount.missing
    return ToolCandidate(
        mount_id=mount.mount_id,
        name=mount.name,
        status=mount.status,
        missing=tuple(need.key.__name__ for need in missing[:_DETAIL_LIMIT]),
        truncated=len(missing) > _DETAIL_LIMIT,
    )


def _dependency(item: ServiceDependency) -> _Dependency:
    if item.binding is not None:
        return _binding(item.binding)
    return UnboundService(
        key=item.key.__name__,
        candidates=item.candidates[:_CANDIDATE_LIMIT],
        truncated=len(item.candidates) > _CANDIDATE_LIMIT,
    )


def _binding(binding: ServiceBinding) -> BoundService:
    return BoundService(
        key=binding.key.__name__,
        mount_id=binding.mount_id,
        provider=binding.provider,
        inherited=binding.inherited,
    )
