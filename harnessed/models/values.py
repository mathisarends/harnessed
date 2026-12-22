import math
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from types import MappingProxyType
from typing import Annotated, Any

from pydantic import ConfigDict, Field, PlainSerializer, PlainValidator

from harnessed.errors import DeclarationError, RecordError

VALUE_CONFIG = ConfigDict(
    strict=True,
    extra="forbid",
    allow_inf_nan=False,
    hide_input_in_errors=True,
    validate_default=True,
)

type JSONValue = Annotated[
    Any,
    PlainValidator(_frozen_json, json_schema_input_type=Any),
    PlainSerializer(to_dict, when_used="json"),
]
type JSONMapping = Annotated[
    Mapping[str, JSONValue],
    PlainValidator(_frozen_json_object, json_schema_input_type=dict[str, Any]),
    PlainSerializer(to_dict, return_type=dict[str, Any], when_used="json"),
]
type NonEmptyText = Annotated[str, Field(min_length=1)]


def freeze(value: object) -> JSONValue:
    match value:
        case None | str() | bool() | int():
            return value
        case float() if math.isfinite(value):
            return value
        case Mapping():
            if any(not isinstance(key, str) for key in value):
                raise DeclarationError("JSON object keys must be strings")
            frozen = {key: freeze(item) for key, item in value.items()}
            return MappingProxyType(frozen)
        case list() | tuple():
            return tuple(freeze(item) for item in value)
        case _:
            raise DeclarationError(f"Not a lossless JSON value: {type(value).__name__}")


def to_dict(value: object) -> Any:  # noqa: ANN401 -- Scalars pass through with their original type.
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: to_dict(getattr(value, item.name)) for item in fields(value)}
    match value:
        case Mapping():
            return {key: to_dict(item) for key, item in value.items()}
        case list() | tuple():
            return [to_dict(item) for item in value]
        case _:
            return value


def unique[T](values: tuple[T, ...]) -> tuple[T, ...]:
    if len(set(values)) != len(values):
        raise RecordError("Values must be unique")
    return values


def _frozen_json_object(value: object) -> Mapping[str, JSONValue]:
    if not isinstance(value, Mapping):
        raise RecordError("Expected a JSON object")
    return _frozen_json(value)


def _frozen_json(value: object) -> JSONValue:
    try:
        return freeze(value)
    except TypeError as error:
        raise RecordError(str(error)) from error
