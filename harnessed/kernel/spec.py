from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from .keys import ServiceKey


@dataclass(frozen=True, slots=True)
class RegistrationName:
    kind: type
    name: str


@dataclass(frozen=True, slots=True)
class PluginSpec:
    __hash__ = None
    name: str
    factory: Callable[..., AsyncGenerator[object, None]]
    needs: tuple[ServiceKey[Any], ...]
    args: tuple[Any, ...]
    # smelt: ignore-next[typing/untyped-dict-field] -- The factory's own signature binds them.
    kwargs: Mapping[str, Any]
    slot: str | None = None
    provides: tuple[ServiceKey[Any], ...] = ()
    observes: tuple[ServiceKey[Any], ...] = ()
    registrations: tuple[RegistrationName, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "kwargs", MappingProxyType(dict(self.kwargs)))
        object.__setattr__(self, "needs", tuple(dict.fromkeys(self.needs)))
        object.__setattr__(self, "provides", tuple(self.provides))
        object.__setattr__(self, "registrations", tuple(self.registrations))
        object.__setattr__(
            self,
            "observes",
            tuple(key for key in dict.fromkeys(self.observes) if key not in self.needs),
        )


@dataclass(frozen=True, slots=True)
class PluginDependencyIssue:
    plugin: PluginSpec
    missing: tuple[ServiceKey[Any], ...]


def awaits_provider(
    spec: PluginSpec,
    waiting: Sequence[PluginSpec],
    available: Callable[[ServiceKey[Any]], bool] | None,
) -> bool:
    providers = (
        other
        for other in waiting
        if other is not spec and any(key in other.provides for key in spec.observes)
    )
    if available is None:
        return any(providers)
    return any(_can_start(provider, waiting, available, path=(spec,)) for provider in providers)


def _can_start(
    spec: PluginSpec,
    waiting: Sequence[PluginSpec],
    available: Callable[[ServiceKey[Any]], bool],
    *,
    path: tuple[PluginSpec, ...],
) -> bool:
    if any(spec is visited for visited in path):
        return False
    visited = (*path, spec)
    return all(
        available(key)
        or any(
            key in other.provides and _can_start(other, waiting, available, path=visited)
            for other in waiting
        )
        for key in spec.needs
    )
