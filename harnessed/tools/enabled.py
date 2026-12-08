from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from harnessed.kernel import PluginScope, RegistrationState, Scope, ServiceKey

from .binding import bind_reader, is_asynchronous

type ToolEnabled = bool | Callable[..., bool]


@dataclass(frozen=True)
class BoundToolEnabled:
    check: Callable[[Scope | PluginScope], bool]
    required_services: tuple[ServiceKey[Any], ...] = ()

    def __call__(self, scope: Scope | PluginScope) -> bool:
        return self.check(scope)


def validate_enabled(enabled: ToolEnabled) -> None:
    if isinstance(enabled, bool):
        return
    if not callable(enabled):
        raise TypeError("Tool enabled must be a bool or synchronous predicate")
    if is_asynchronous(enabled):
        raise TypeError("Tool enabled predicates must be synchronous and return a bool")


def bind_enabled(
    enabled: ToolEnabled, callback: Callable[..., object], owner: Scope | RegistrationState
) -> BoundToolEnabled:
    """Bind a condition to the tool's mount, resolving its services for each check."""
    validate_enabled(enabled)
    if isinstance(enabled, bool):
        return BoundToolEnabled(lambda _: enabled)
    reader = bind_reader(
        enabled, callback, owner, subject="Tool enabled predicate", expects="a bool"
    )

    def check(scope: Scope | PluginScope) -> bool:
        if not reader.ready(scope):
            return False
        result = reader.read(scope)
        if not isinstance(result, bool):
            raise TypeError("Tool enabled predicates must return a bool")
        return result

    return BoundToolEnabled(check, reader.required_services)
