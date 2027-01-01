from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

from harnessed.kernel import PluginStatus
from harnessed.models import VALUE_CONFIG
from harnessed.tools import ToolAvailability, ToolDisabledReason

LIST_LIMIT = 40
DETAIL_LIMIT = 12
CANDIDATE_LIMIT = 4
_LABEL_LIMIT = 80


def _label(name: str) -> str:
    if len(name) <= _LABEL_LIMIT:
        return name
    return name[:_LABEL_LIMIT] + "…"


type _Label = Annotated[str, AfterValidator(_label)]
type _Details[T] = Annotated[tuple[T, ...], Field(max_length=DETAIL_LIMIT)]


class _Result(BaseModel, frozen=True):
    model_config = VALUE_CONFIG


class PluginSummary(_Result):
    mount_id: str
    name: _Label
    status: PluginStatus


class PluginList(_Result):
    plugins: tuple[PluginSummary, ...] = Field(max_length=LIST_LIMIT)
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
    candidates: tuple[str, ...] = Field(max_length=CANDIDATE_LIMIT)
    truncated: bool


type Dependency = Annotated[BoundService | UnboundService, Field(discriminator="type")]


class ServiceList(_Result):
    services: tuple[BoundService, ...] = Field(max_length=LIST_LIMIT)
    truncated: bool


class PluginDetails(PluginSummary):
    slot: _Label | None
    needs: _Details[Dependency]
    observes: _Details[Dependency]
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
    candidates: tuple[ToolCandidate, ...] = Field(max_length=CANDIDATE_LIMIT)
    truncated: bool
    cause: Literal["unknown"] | None = Field(default=None, exclude_if=lambda value: value is None)


class UnknownAvailability(_Result):
    # smelt: ignore[modeling/prefer-str-enum-discriminator] -- The registry never returns it.
    availability: Literal["unknown"] = "unknown"
    cause: Literal["unknown"] = "unknown"


# smelt: ignore[modeling/discriminator-name-convention] -- Documented public result field.
type ToolReport = Annotated[
    AvailableTool | DisabledTool | MissingToolServices | UnregisteredTool | UnknownAvailability,
    Field(discriminator="availability"),
]
