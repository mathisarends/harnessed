from collections.abc import Callable, Mapping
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
        if name in self._options:
            raise ConfigError(f"Two options are named {name!r}; the model cannot tell them apart")
        self._options[name] = _Option(criteria, named_call(method, args, kwargs))

    def choice(self, instructions: JsonValue) -> OptionChoice:
        criteria = {name: option.criteria for name, option in self._options.items()}
        calls = {name: option.call for name, option in self._options.items()}
        return OptionChoice(
            Choice(instructions, MappingProxyType(criteria)), MappingProxyType(calls)
        )


def named_call(
    method: Callable[..., Any], positional: tuple[object, ...], named: Mapping[str, Any]
) -> ToolCall:
    if positional:
        raise DeclarationError("Pass tool arguments by name")
    reference = tool_reference(method)
    return ToolCall(reference.name, call_arguments(reference, dict(named)))


class _Option(NamedTuple):
    criteria: JsonValue
    call: ToolCall
