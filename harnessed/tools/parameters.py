from dataclasses import dataclass
from typing import Annotated, Any, TypeAliasType, get_args, get_origin

from pydantic import BaseModel

from harnessed.errors import DeclarationError
from harnessed.kernel import Inject, InjectMarker

from .conditions import ToolCondition, validate_condition


class DisabledToolParameterError(ValueError):
    pass


@dataclass(frozen=True, kw_only=True, slots=True)
class ToolParameter:
    when: ToolCondition | None = None

    def __post_init__(self) -> None:
        validate_condition(self.when)


def parameter_condition(annotation: object) -> ToolParameter | None:
    conditions: list[ToolParameter] = []
    injected = False
    while isinstance(annotation, TypeAliasType) or get_origin(annotation) is Annotated:
        if isinstance(annotation, TypeAliasType):
            annotation = annotation.__value__
        else:
            annotation, *metadata = get_args(annotation)
            conditions.extend(item for item in metadata if isinstance(item, ToolParameter))
            injected = injected or any(isinstance(item, InjectMarker) for item in metadata)
    if len(conditions) > 1:
        raise DeclarationError("A tool parameter may declare only one ToolParameter")
    if conditions and (injected or get_origin(annotation) is Inject):
        raise DeclarationError("ToolParameter cannot annotate an injected parameter")
    _reject_nested_conditions(
        annotation,
        set(),
        message="ToolParameter must annotate a signature parameter, not a nested value",
    )
    if conditions:
        return conditions[0]
    return None


def reject_model_conditions(model: type[BaseModel]) -> None:
    _reject_nested_conditions(
        model,
        set(),
        message="ToolParameter supports signature parameters, not params model fields",
    )


def _reject_nested_conditions(annotation: object, seen: set[Any], *, message: str) -> None:
    match annotation:
        case ToolParameter():
            raise DeclarationError(message)
        case TypeAliasType():
            if annotation in seen:
                return
            seen.add(annotation)
            _reject_nested_conditions(annotation.__value__, seen, message=message)
        case type() if issubclass(annotation, BaseModel):
            if annotation in seen:
                return
            seen.add(annotation)
            for field in annotation.model_fields.values():
                _reject_nested_conditions(field.rebuild_annotation(), seen, message=message)
        case _:
            for argument in get_args(annotation):
                _reject_nested_conditions(argument, seen, message=message)
