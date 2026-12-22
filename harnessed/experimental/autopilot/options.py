from collections.abc import Callable
from typing import Any, Concatenate, NamedTuple

from pydantic import JsonValue

from harnessed.errors import ConfigError, DeclarationError, NotFoundError
from harnessed.models import ToolCall
from harnessed.tools.references import call_arguments, tool_reference


class Options:
    def __init__(self) -> None:
        self._options: dict[str, _Option] = {}

    @property
    def criteria(self) -> dict[str, JsonValue]:
        return {name: option.criteria for name, option in self._options.items()}

    def add[**P](
        self,
        name: str,
        criteria: JsonValue,
        method: Callable[Concatenate[Any, P], Any],
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> None:
        if args:
            raise DeclarationError("Options pass tool arguments by name")
        if name in self._options:
            raise ConfigError(f"Two options are named {name!r}; the model cannot tell them apart")
        reference = tool_reference(method)
        arguments = call_arguments(reference, dict(kwargs))
        self._options[name] = _Option(criteria, ToolCall(reference.name, arguments))

    def __getitem__(self, name: str) -> ToolCall:
        option = self._options.get(name)
        if option is None:
            raise NotFoundError(f"No option is named {name!r}")
        return option.call


class _Option(NamedTuple):
    criteria: JsonValue
    call: ToolCall
