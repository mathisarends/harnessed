from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any

from harnessed.kernel import ServiceKey
from harnessed.models import ToolDefinition


class ToolAvailability(StrEnum):
    AVAILABLE = "available"
    MISSING_SERVICES = "missing_services"
    DISABLED = "disabled"
    NOT_REGISTERED = "not_registered"


class ToolDisabledReason(StrEnum):
    CONDITION = "condition"
    UNREACHABLE = "unreachable"
    NO_CHOICES = "no_choices"


@dataclass(frozen=True, slots=True)
class ToolOwnership:
    """Names declared by mount ID and current registration owners by tool name."""

    declared: Mapping[str, tuple[str, ...]]
    registered: Mapping[str, str | None]

    def __post_init__(self) -> None:
        object.__setattr__(self, "declared", MappingProxyType(dict(self.declared)))
        object.__setattr__(self, "registered", MappingProxyType(dict(self.registered)))


@dataclass(frozen=True)
class ToolExplanation:
    """An availability snapshot of the current registration, without authorizing a call.

    NOT_REGISTERED also covers tools whose plugin has not activated. No dormant
    plugin declarations are inferred from the registry.
    """

    name: str
    availability: ToolAvailability
    definition: ToolDefinition | None = None
    missing_services: tuple[ServiceKey[Any], ...] = ()
    mount_id: str | None = None
    disabled_reason: ToolDisabledReason | None = None
