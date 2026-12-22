from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import UnionType
from typing import Annotated, Any, TypeAliasType, Union, get_args, get_origin, override

from pydantic import PydanticUserError, TypeAdapter
from pydantic.json_schema import GenerateJsonSchema

from harnessed.models import JSONMapping, JSONValue, ToolResult, freeze

from .directory import ToolSearchSource
from .info import ToolInfo

TEXT_RESULT: JSONMapping = freeze({"type": "string"})
_ANY_RESULT: JSONMapping = freeze({})


@dataclass(frozen=True, slots=True)
class OfferedTool:
    __hash__ = None

    info: ToolInfo
    source: ToolSearchSource
    returns: JSONMapping


def result_schema(hints: Mapping[str, object], *, is_text: Callable[[type], bool]) -> JSONMapping:
    if "return" not in hints:
        return _ANY_RESULT
    members = _members(hints["return"])
    values = [member for member in members if not _renders_text(member, is_text)]
    if not values:
        return TEXT_RESULT
    union: Any = values[0]
    for member in values[1:]:
        union = union | member
    try:
        adapter: TypeAdapter[Any] = TypeAdapter(union)
        schema: dict[str, JSONValue] = adapter.json_schema(
            by_alias=False, mode="serialization", schema_generator=_ResultSchema
        )
    except (PydanticUserError, TypeError):
        return _ANY_RESULT
    if len(values) == len(members):
        return freeze(schema)
    definitions = schema.pop("$defs", {})
    return freeze({"anyOf": [schema, {"type": "string"}], "$defs": definitions})


class _ResultSchema(GenerateJsonSchema):
    @override
    def field_is_required(self, field: Any, total: bool) -> bool:
        if field["type"] == "typed-dict-field":
            return super().field_is_required(field, total)
        return True


def _members(annotation: object) -> tuple[Any, ...]:
    while isinstance(annotation, TypeAliasType) or get_origin(annotation) is Annotated:
        if isinstance(annotation, TypeAliasType):
            annotation = annotation.__value__
        else:
            annotation = get_args(annotation)[0]
    if get_origin(annotation) in (Union, UnionType):
        return get_args(annotation)
    return (annotation,)


def _renders_text(member: object, is_text: Callable[[type], bool]) -> bool:
    return isinstance(member, type) and (issubclass(member, ToolResult) or is_text(member))
