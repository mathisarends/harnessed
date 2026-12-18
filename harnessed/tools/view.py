from collections.abc import Callable, Iterator, Mapping

from harnessed.kernel import Scope
from harnessed.models import ToolDefinition

from .availability import ToolExplanation
from .info import ToolInfo
from .references import ToolReference, ToolSelector
from .registry import ToolRegistry


class SessionTools(Mapping[str, ToolDefinition]):
    def __init__(self, registry: ToolRegistry, scope: Scope) -> None:
        self._registry = registry
        self._ctx = scope

    def __getitem__(self, name: str) -> ToolDefinition:
        for definition in self._registry.visible_definitions(self._ctx):
            if definition.name == name:
                return definition
        raise KeyError(name)

    def __iter__(self) -> Iterator[str]:
        return (definition.name for definition in self._registry.visible_definitions(self._ctx))

    def __len__(self) -> int:
        return len(self._registry.visible_definitions(self._ctx))

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self)

    def explain(self, name: str | Callable[..., object] | ToolReference) -> ToolExplanation:
        return self._registry.explain(name, scope=self._ctx)

    def resolve(self, selector: ToolSelector) -> ToolInfo | None:
        return self._registry.resolve(selector, scope=self._ctx)
