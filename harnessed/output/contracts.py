import json
from collections import Counter
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, cast, get_origin

from pydantic import ConfigDict, TypeAdapter, ValidationError, create_model

from harnessed.errors import ConfigError, OutputValidationError
from harnessed.models import ModelRequest, OutputMode, OutputSchema, freeze, to_dict

FINAL_ANSWER = "final_answer"


def without_output(request: ModelRequest) -> ModelRequest:
    tools = request.tools
    if request.output_schema is not None and request.output_schema.mode is OutputMode.TOOL:
        tools = tuple(tool for tool in tools if tool.name != FINAL_ANSWER)
    return replace(request, tools=tools, output_schema=None)


def _reject_constant(value: str) -> None:
    raise OutputValidationError(f"Non-finite JSON constant: {value}")


@dataclass(frozen=True, slots=True)
class CompiledOutput[T]:
    definition: OutputSchema
    output_type: type[T]
    wire_adapter: TypeAdapter[Any]

    def parse(self, value: str | dict) -> tuple[T, Any]:
        text = value if isinstance(value, str) else json.dumps(to_dict(value), allow_nan=False)
        parsed = self.wire_adapter.validate_json(text, strict=True)
        data = freeze(json.loads(text, parse_constant=_reject_constant))
        return cast(T, parsed.output if self.definition.wrapped else parsed), data


def _output_key(output: object) -> str:
    if isinstance(output, type) and get_origin(output) is None:
        return f"{output.__module__}:{output.__qualname__}"
    return str(output)


class OutputTypes:
    def __init__(self) -> None:
        self._types: dict[str, CompiledOutput[Any]] = {}

    def register[T](self, output: type[T]) -> CompiledOutput[T]:
        key = _output_key(output)
        if known := self._types.get(key):
            if known.output_type != output:
                raise ConfigError(f"Output types named {key!r} are different Python validators")
            return known
        try:
            wire_adapter: TypeAdapter[Any] = TypeAdapter(output)
            schema = wire_adapter.json_schema()
            wrapped = schema.get("type") != "object"
            if wrapped:
                wire_adapter = TypeAdapter(
                    create_model(
                        "StructuredAnswer",
                        __config__=ConfigDict(extra="forbid", strict=True),
                        output=(output, ...),
                    )
                )
                schema = wire_adapter.json_schema()
            definition = OutputSchema(
                key,
                getattr(output, "__name__", "response"),
                schema,
                wrapped,
            )
        except Exception as error:
            raise ConfigError(f"Output types must have a Pydantic JSON schema: {error}") from error
        compiled = CompiledOutput(definition, output, wire_adapter)
        self._types[key] = compiled
        return compiled

    def schema(self, key: str) -> OutputSchema:
        return self.resolve(key).definition

    def resolve(self, key: str) -> CompiledOutput[Any]:
        if known := self._types.get(key):
            return known
        raise ConfigError(
            f"Restore output type {key!r} before resuming: "
            "agent.session(id, restore_outputs=[YourOutputType])"
        )


class OutputValues:
    def __init__(self) -> None:
        self._values: dict[str, tuple[str, Any]] = {}
        self._active: Counter[str] = Counter()

    def hold(self, schema: OutputSchema | None) -> None:
        if schema is not None:
            self._active[schema.id] += 1

    def release(self, schema: OutputSchema | None) -> None:
        if schema is not None:
            self._active[schema.id] -= 1
            if not self._active[schema.id]:
                del self._active[schema.id]
        self._prune()

    @contextmanager
    def expect(self, schema: OutputSchema | None) -> Generator[None]:
        self.hold(schema)
        try:
            yield
        finally:
            self.release(schema)

    def __contains__(self, event_id: str) -> bool:
        return event_id in self._values

    def put(self, event_id: str, schema_id: str, value: object) -> None:
        self._values[event_id] = (schema_id, value)
        self._prune()

    def pop(self, event_id: str) -> object:
        return self._values.pop(event_id)[1]

    def _prune(self) -> None:
        for event_id, (schema_id, _) in tuple(self._values.items()):
            if len(self._values) <= 128:
                break
            if schema_id not in self._active:
                del self._values[event_id]


def validation_note(error: Exception) -> str:
    if isinstance(error, ValidationError):
        details = [
            f"{'.'.join(map(str, item['loc'])) or 'answer'}: {item['type']}"
            for item in error.errors(include_input=False, include_url=False)
        ]
        return "Invalid structured answer. Correct these fields: " + "; ".join(details[:12])
    return "Invalid structured answer. Return a JSON value matching the declared response schema."
