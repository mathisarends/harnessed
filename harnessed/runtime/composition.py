import warnings
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from harnessed.errors import PluginConflict, PluginDependencyError, PluginDependencyWarning
from harnessed.kernel import (
    Scope,
    ServiceKey,
    as_plugin_spec,
)
from harnessed.models import Model

from .plugin import Plugin, Service

_LOOP_SLOT = "loop"
_MODEL_SLOT = "model"


@dataclass(frozen=True, slots=True)
class PluginDescription:
    """A configured recipe's static declarations."""

    name: str
    slot: str | None
    needs: tuple[ServiceKey[Any], ...]
    provides: tuple[ServiceKey[Any], ...]
    observes: tuple[ServiceKey[Any], ...] = ()


@dataclass(frozen=True, slots=True)
class CompositionDescription:
    """The configured plugins in mount order, independent of live mount state.

    ``model`` and ``loop`` summarize the plugins in those slots; either is None
    while its slot is empty. ``fixed`` holds what a session mounts before the
    listed plugins.
    """

    model: str | None
    loop: str | None
    plugins: tuple[PluginDescription, ...]
    fixed: tuple[PluginDescription, ...] = ()
    host: tuple[PluginDescription, ...] = ()

    def __str__(self) -> str:
        lines = [
            f"Model: {self.model}",
            f"Loop: {self.loop}",
            f"Composition ({len(self.plugins)} plugins)",
        ]
        from_host = _provided(self.host) - _provided((*self.fixed, *self.plugins))
        for plugin in self.plugins:
            lines.extend(_described(plugin, from_host))
        if self.fixed:
            lines.append("Fixed")
            for plugin in self.fixed:
                lines.extend(_described(plugin))
        if self.host:
            lines.append("Host")
            for plugin in self.host:
                lines.extend(_described(plugin))
        return "\n".join(lines)


def compose_plugins(
    plugins: Iterable[Plugin], *, fixed: Iterable[Plugin] = ()
) -> CompositionDescription:
    """Describe the supplied recipes in order; a slot may be claimed only once.

    Nothing is replaced or removed implicitly: two recipes claiming the same
    slot raise ``PluginConflict`` naming both. ``fixed`` recipes are described
    separately and claim no slot.
    """
    descriptions: list[PluginDescription] = []
    claimed: dict[str, str] = {}
    model: str | None = None
    loop: str | None = None
    for value in plugins:
        spec = as_plugin_spec(value)
        if spec.slot is not None:
            previous = claimed.get(spec.slot)
            if previous is not None:
                raise PluginConflict(
                    f"Multiple plugins in slot {spec.slot!r}: {previous}, {spec.name}"
                )
            claimed[spec.slot] = spec.name
        if isinstance(value, Service) and value.key is Model:
            model = value.value.info.name
        elif spec.slot == _MODEL_SLOT and isinstance(value, Model):
            # A plugin that fills the model slot can be the model itself.
            model = value.info.name
        if spec.slot == _LOOP_SLOT:
            loop = repr(value)
        descriptions.append(_description(value))
    always = tuple(_description(value) for value in fixed)
    return CompositionDescription(model, loop, tuple(descriptions), always)


def _description(plugin: Plugin) -> PluginDescription:
    spec = as_plugin_spec(plugin)
    return PluginDescription(spec.name, spec.slot, spec.needs, spec.provides, spec.observes)


def _provided(plugins: Iterable[PluginDescription]) -> set[ServiceKey[Any]]:
    keys: set[ServiceKey[Any]] = set()
    for plugin in plugins:
        keys.update(plugin.provides)
    return keys


def _described(plugin: PluginDescription, from_host: Collection[ServiceKey[Any]] = ()) -> list[str]:
    lines = [f"  {plugin.name}"]
    if plugin.slot is not None:
        lines.append(f"    slot: {plugin.slot}")
    for label, keys in (
        ("needs", plugin.needs),
        ("observes", plugin.observes),
        ("provides", plugin.provides),
    ):
        if keys:
            names = []
            for key in keys:
                name = key.__name__
                if key in from_host:
                    name += " (host)"
                names.append(name)
            lines.append(f"    {label}: {', '.join(names)}")
    return lines


class PluginValidation(StrEnum):
    """How an agent handles plugins still waiting at session startup."""

    ERROR = "error"
    WARN = "warn"


def validate_plugins(scope: Scope, policy: PluginValidation) -> None:
    """Check a settled session scope before starting its runtime."""
    issues = scope.plugin_diagnostics()
    if not issues:
        return
    if policy == PluginValidation.ERROR:
        raise PluginDependencyError(issues)
    warnings.warn(PluginDependencyWarning(issues), stacklevel=2)
