from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from harnessed.kernel import ServiceKey
from harnessed.models import ToolDefinition

from .info import ToolInfo


class ToolInvocation(StrEnum):
    DIRECT = "direct"
    SCRIPT = "script"


@dataclass(frozen=True, slots=True)
class ToolRouting:
    direct: Callable[[ToolInfo], bool]


class ToolAvailability(StrEnum):
    AVAILABLE = "available"
    MISSING_SERVICES = "missing_services"
    DISABLED = "disabled"
    NOT_REGISTERED = "not_registered"


class ToolDisabledReason(StrEnum):
    CONDITION = "condition"
    UNREACHABLE = "unreachable"


@dataclass(frozen=True, slots=True)
class ToolOwnership:
    declared: Mapping[str, tuple[str, ...]]
    registered: Mapping[str, str | None]

    def __post_init__(self) -> None:
        object.__setattr__(self, "declared", MappingProxyType(dict(self.declared)))
        object.__setattr__(self, "registered", MappingProxyType(dict(self.registered)))


@dataclass(frozen=True, slots=True)
class ToolExplanation:
    name: str
    availability: ToolAvailability
    definition: ToolDefinition | None = None
    missing_services: tuple[ServiceKey[Any], ...] = ()
    mount_id: str | None = None
    disabled_reason: ToolDisabledReason | None = None
    invocation: ToolInvocation | None = None
