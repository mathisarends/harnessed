from collections.abc import AsyncGenerator, Callable, Iterable
from functools import wraps
from typing import Any

from harnessed.kernel import PluginSpec, ServiceKey

type Factory = Callable[..., AsyncGenerator[object, None]]
type Recipe = Callable[..., PluginSpec]


def kernel_recipe(
    fn: Factory | None = None,
    /,
    *,
    needs: Iterable[ServiceKey[Any]] = (),
    name: str | None = None,
    slot: str | None = None,
) -> Recipe | Callable[[Factory], Recipe]:
    def decorate(factory: Factory) -> Recipe:
        @wraps(factory)
        def configure(*args: object, **kwargs: object) -> PluginSpec:
            dependencies = tuple(dict.fromkeys(needs))
            return PluginSpec(name or factory.__name__, factory, dependencies, args, kwargs, slot)

        return configure

    return decorate(fn) if fn is not None else decorate
