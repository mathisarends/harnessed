import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from pydantic import TypeAdapter

from harnessed.errors import HarnessedError
from harnessed.models import JSONMapping, JSONValue, TextPart, ToolResult, ToolStatus
from harnessed.tools import ToolContext

from .catalog import ScriptCatalog, ScriptFunction
from .signatures import SIGNATURE_FUNCTION

type HostFunction = Callable[..., Awaitable[object] | object]

_ARGUMENTS_ADAPTER: TypeAdapter[dict[str, Any]] = TypeAdapter(dict[str, Any])


class ScriptCallError(HarnessedError, RuntimeError):
    pass


class ScriptCallDenied(HarnessedError, PermissionError):
    pass


class ScriptArgumentError(HarnessedError, TypeError):
    pass


class ScriptCalls:
    def __init__(self, context: ToolContext, catalog: ScriptCatalog, *, max_calls: int) -> None:
        self._context = context
        self._catalog = catalog
        self._max_calls = max_calls
        self._count = 0
        self._running: list[str] = []

    @property
    def unfinished(self) -> tuple[str, ...]:
        return tuple(self._running)

    def functions(self) -> dict[str, HostFunction]:
        functions: dict[str, HostFunction] = {
            name: self._bind(function) for name, function in self._catalog.functions.items()
        }
        functions[SIGNATURE_FUNCTION] = self._signature
        return functions

    def _signature(self, name: str) -> str:
        signature = self._catalog.signature(name)
        if signature is not None:
            return signature
        hint = self._catalog.hint(name)
        raise ScriptCallError(f"There is no function {name!r}. {hint or ''}".rstrip())

    def _bind(self, function: ScriptFunction) -> HostFunction:
        # smelt: ignore-next[typing/implicit-keyword-contract] -- Each tool declares its own.
        async def call(*args: object, **kwargs: object) -> object:
            return await self._call(function, args, kwargs)

        return call

    async def _call(
        self, function: ScriptFunction, args: tuple[object, ...], kwargs: Mapping[str, object]
    ) -> object:
        problem = _argument_problem(function, args, kwargs)
        if problem is not None:
            raise ScriptArgumentError(f"{function.name}() {problem}\n{function.signature.text}")
        if self._count >= self._max_calls:
            raise ScriptCallError(f"This script reached its limit of {self._max_calls} tool calls")
        self._count += 1
        arguments = _ARGUMENTS_ADAPTER.dump_python(dict(kwargs), mode="json")
        self._running.append(function.name)
        result = await self._context.call_tool(function.tool_name, arguments)
        self._running.remove(function.name)
        return _value(function, result)


def _argument_problem(
    function: ScriptFunction, args: tuple[object, ...], kwargs: Mapping[str, object]
) -> str | None:
    if args:
        return "takes keyword arguments only"
    parameters = function.tool.info.definition.parameters
    properties = parameters.get("properties")
    known = properties.keys() if isinstance(properties, Mapping) else frozenset[str]()
    if parameters.get("additionalProperties") is False:
        unknown = sorted(kwargs.keys() - known)
        if unknown:
            return f"got unexpected arguments: {', '.join(unknown)}"
    required = parameters.get("required")
    if isinstance(required, tuple):
        missing = [name for name in required if name not in kwargs]
        if missing:
            return f"is missing arguments: {', '.join(map(str, missing))}"
    return None


def _value(function: ScriptFunction, result: ToolResult) -> object:
    ran = result.status is ToolStatus.OK or result.exit_code is not None
    if ran:
        return _decode(result, function.tool.returns)
    message = result.text
    if function.tool_name not in message:
        message = f"{function.name}: {message}"
    if result.status is ToolStatus.DENIED:
        raise ScriptCallDenied(message)
    if result.text.startswith("ValidationError"):
        message = f"{message}\n{function.signature.text}"
    raise ScriptCallError(message)


def _decode(result: ToolResult, returns: JSONMapping) -> JSONValue:
    if isinstance(result.content, str):
        parts = [result.content]
    else:
        parts = [part.text for part in result.content if isinstance(part, TextPart)]
        if len(parts) < len(result.content):
            omitted = len(result.content) - len(parts)
            return f"{result.text}\n[Scripts receive no images: {omitted} omitted]".lstrip()
    kinds = _json_types(returns, returns)
    if kinds != {"string"}:
        for text in dict.fromkeys((result.text, *reversed(parts))):
            value = _parse(text)
            if not isinstance(value, str) and (not kinds or _json_type(value) in kinds):
                return value
    return result.text


def _parse(text: str) -> JSONValue:
    try:
        return json.loads(text)
    except ValueError:
        return text


def _json_type(value: JSONValue) -> str:
    match value:
        case None:
            return "null"
        case bool():
            return "boolean"
        case int() | float():
            return "number"
        case str():
            return "string"
        case Mapping():
            return "object"
        case _:
            return "array"


def _json_types(schema: JSONMapping, root: JSONMapping) -> frozenset[str]:
    reference = schema.get("$ref")
    if isinstance(reference, str):
        definitions = root.get("$defs")
        target = (
            definitions.get(reference.rpartition("/")[2])
            if isinstance(definitions, Mapping)
            else None
        )
        return _json_types(target, root) if isinstance(target, Mapping) else frozenset()
    found: set[str] = set()
    for key in ("anyOf", "oneOf"):
        options = schema.get(key)
        if isinstance(options, tuple):
            for option in options:
                kinds = _json_types(option, root) if isinstance(option, Mapping) else frozenset()
                if not kinds:
                    return frozenset()
                found |= kinds
    kinds = schema.get("type")
    names = kinds if isinstance(kinds, tuple) else (kinds,)
    found.update("number" if name == "integer" else name for name in names if isinstance(name, str))
    return frozenset(found)
