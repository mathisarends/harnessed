from collections.abc import Callable
from types import MappingProxyType
from typing import Any, Concatenate, NamedTuple

from pydantic import JsonValue

from harnessed.errors import ConfigError, DeclarationError
from harnessed.models import ToolCall
from harnessed.tools.references import call_arguments, tool_reference

from .questions import Choice, OptionChoice


class Options:
    def __init__(self) -> None:
        self._options: dict[str, _Option] = {}

    def __len__(self) -> int:
        return len(self._options)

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

    def choice(self, instructions: JsonValue) -> OptionChoice:
        criteria = {name: option.criteria for name, option in self._options.items()}
        calls = {name: option.call for name, option in self._options.items()}
        return OptionChoice(
            Choice(instructions, MappingProxyType(criteria)), MappingProxyType(calls)
        )


class _Option(NamedTuple):
    criteria: JsonValue
    call: ToolCall
