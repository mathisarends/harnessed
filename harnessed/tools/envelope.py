from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from functools import cache
from types import MappingProxyType
from typing import Any, NamedTuple, Self, TypeGuard

from pydantic import BaseModel, RootModel

from harnessed.errors import ConfigError, DeclarationError
from harnessed.models import JSONValue, ToolCall, ToolDefinition, freeze, to_dict

from .info import ToolEnvelope, ToolInfo

logger = logging.getLogger(__name__)

type EnvelopeSelector = Callable[[ToolInfo], bool]


class InvalidEnvelope(StrEnum):
    ERROR = "error"
    DROP = "drop"


class EnvelopePosition(StrEnum):
    LEADING = "leading"
    TRAILING = "trailing"


class EnvelopePart(NamedTuple):
    model: type[BaseModel]
    on_invalid: InvalidEnvelope
    position: EnvelopePosition = EnvelopePosition.LEADING


def envelope_value[T: BaseModel](call: ToolCall, model: type[T]) -> T | None:
    names = tuple(_envelope_schema(model).properties)
    if not any(name in call.arguments for name in names):
        return None
    try:
        return _validate(model, call.arguments, names)
    except ValueError:
        return None


def envelope_selector(select: EnvelopeSelector | None) -> EnvelopeSelector | None:
    if select is not None and (not callable(select) or inspect.iscoroutinefunction(select)):
        raise DeclarationError("Envelope select must be a synchronous callable receiving ToolInfo")
    return select


def envelope_models(models: Iterable[type[BaseModel]]) -> tuple[type[BaseModel], ...]:
    if isinstance(models, type):
        raise DeclarationError("envelope must be a tuple of Pydantic models")
    resolved = tuple(models)
    for model in resolved:
        _validate_envelope_model(model)
    if len(set(resolved)) != len(resolved):
        raise ConfigError("Tool envelope models must be distinct")
    return resolved


def is_object_model(value: object) -> TypeGuard[type[BaseModel]]:
    if not isinstance(value, type) or not issubclass(value, BaseModel):
        return False
    return value is not BaseModel and not issubclass(value, RootModel)


def _validate_envelope_model(model: object) -> None:
    if not is_object_model(model):
        raise DeclarationError(
            "Tool envelopes must be Pydantic BaseModel subclasses, not RootModel"
        )
    _ = _envelope_schema(model)


@dataclass(frozen=True, slots=True)
class EnvelopeLayout:
    definition: ToolDefinition
    bindings: tuple[_EnvelopeBinding, ...] = ()
    reserved_names: frozenset[str] = frozenset()

    @classmethod
    def build(
        cls,
        definition: ToolDefinition,
        models: tuple[type[BaseModel], ...],
        *,
        shared: Sequence[EnvelopePart] = (),
        skip_conflicts: bool = False,
        reserved_names: frozenset[str] = frozenset(),
    ) -> Self:
        shared = [part for part in _distinct(shared) if part.model not in models]
        if not models and not shared:
            return cls(definition, reserved_names=reserved_names)
        parameters: dict[str, Any] = to_dict(definition.parameters)
        if "$ref" in parameters or parameters.get("type", "object") != "object":
            error = f"Tool {definition.name!r} needs an object parameter schema to accept envelopes"
            if models or not skip_conflicts:
                raise ConfigError(error)
            logger.warning("Skipping registry envelopes: %s", error)
            return cls(definition)
        own: dict[str, Any] = parameters.get("properties", {})
        admit = _EnvelopeAdmission(
            definition.name, set(own) | reserved_names, definition.parameters.get("$defs", {})
        )
        declared = [EnvelopePart(model, InvalidEnvelope.ERROR) for model in models]
        for part in declared:
            if (conflict := admit(part.model)) is not None:
                raise ConfigError(conflict)
        accepted: list[EnvelopePart] = []
        for part in shared:
            if (conflict := admit(part.model)) is None:
                accepted.append(part)
            elif skip_conflicts:
                logger.warning("Skipping registry envelope: %s", conflict)
            else:
                raise ConfigError(conflict)
        leading = (
            *(part for part in accepted if part.position is EnvelopePosition.LEADING),
            *declared,
        )
        trailing = tuple(part for part in accepted if part.position is EnvelopePosition.TRAILING)
        parts = (*leading, *trailing)
        if not parts:
            return cls(definition, reserved_names=reserved_names)
        before, required_before = _merged_schema(leading)
        after, required_after = _merged_schema(trailing)
        parameters["type"] = "object"
        parameters["properties"] = before | own | after
        parameters["required"] = [
            *required_before,
            *parameters.get("required", ()),
            *required_after,
        ]
        if not parameters["required"]:
            del parameters["required"]
        if admit.definitions:
            parameters["$defs"] = admit.definitions
        merged = replace(definition, parameters=parameters)
        return cls(
            merged,
            tuple(
                _EnvelopeBinding(
                    part.model, tuple(_envelope_schema(part.model).properties), part.on_invalid
                )
                for part in parts
            ),
            reserved_names,
        )

    def split(
        self, arguments: Mapping[str, JSONValue]
    ) -> tuple[ToolEnvelope, Mapping[str, JSONValue]]:
        if not self.bindings:
            return ToolEnvelope(), arguments
        values: list[BaseModel] = []
        envelope_names: set[str] = set()
        for binding in self.bindings:
            try:
                values.append(_validate(binding.model, arguments, binding.names))
            except ValueError:
                if binding.on_invalid is InvalidEnvelope.ERROR:
                    raise
                logger.debug("Dropped invalid envelope %s", binding.model.__name__, exc_info=True)
            envelope_names.update(binding.names)
        remaining = {name: value for name, value in arguments.items() if name not in envelope_names}
        return ToolEnvelope(tuple(values)), MappingProxyType(remaining)


class _EnvelopeBinding(NamedTuple):
    model: type[BaseModel]
    names: tuple[str, ...]
    on_invalid: InvalidEnvelope


class _EnvelopeAdmission:
    def __init__(self, tool: str, names: set[str], definitions: Mapping[str, Any]) -> None:
        self._tool = tool
        self._parameters = frozenset(names)
        self._names = set(names)
        self.definitions = dict(definitions)

    def __call__(self, model: type[BaseModel]) -> str | None:
        schema = _envelope_schema(model)
        for name in schema.properties:
            if name in self._parameters:
                return (
                    f"Envelope {model.__name__} field {name!r} conflicts with a "
                    f"parameter of tool {self._tool!r}"
                )
            if name in self._names:
                return (
                    f"Envelope {model.__name__} field {name!r} conflicts with another "
                    f"envelope of tool {self._tool!r}"
                )
        for name, value in schema.definitions.items():
            if name in self.definitions and self.definitions[name] != value:
                return (
                    f"Envelope {model.__name__} schema definition {name!r} conflicts "
                    f"with tool {self._tool!r}"
                )
        self._names.update(schema.properties)
        self.definitions.update(schema.definitions)
        return None


def _merged_schema(parts: Iterable[EnvelopePart]) -> tuple[dict[str, JSONValue], list[str]]:
    properties: dict[str, JSONValue] = {}
    required: list[str] = []
    for part in parts:
        schema = _envelope_schema(part.model)
        properties.update(schema.properties)
        required.extend(schema.required)
    return properties, required


def _distinct(parts: Iterable[EnvelopePart]) -> list[EnvelopePart]:
    seen: set[type[BaseModel]] = set()
    distinct: list[EnvelopePart] = []
    for part in parts:
        if part.model not in seen:
            seen.add(part.model)
            distinct.append(part)
    return distinct


def _validate[T: BaseModel](
    model: type[T], arguments: Mapping[str, object], names: Iterable[str]
) -> T:
    fields = {name: arguments[name] for name in names if name in arguments}
    return model.model_validate_json(
        json.dumps(
            to_dict(fields),
            allow_nan=False,
        ),
        strict=True,
    )


@dataclass(frozen=True, slots=True)
class _EnvelopeSchema:
    properties: Mapping[str, JSONValue]
    required: tuple[str, ...]
    definitions: Mapping[str, JSONValue]


@cache
def _envelope_schema(model: type[BaseModel]) -> _EnvelopeSchema:
    schema = model.model_json_schema(by_alias=True)
    definitions: dict[str, Any] = schema.get("$defs", {})
    if "$ref" in schema:
        schema = dict(definitions[schema["$ref"].removeprefix("#/$defs/")])
    properties: dict[str, Any] = schema.get("properties", {})
    if schema.get("type") != "object" or not properties:
        raise DeclarationError(f"Envelope {model.__name__} must define object fields")
    return _EnvelopeSchema(
        freeze(properties), tuple(schema.get("required", ())), freeze(definitions)
    )
