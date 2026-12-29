from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, ClassVar

from harnessed.errors import DeclarationError
from harnessed.kernel import PluginBase, binding_plan
from harnessed.models import JSONValue

from .arguments import ToolArguments


@dataclass(frozen=True, slots=True)
class ToolReference:
    name: str
    declaration: Callable = field(repr=False)
    owner: Any = field(default=None, repr=False)

    def matches(self, callback: Callable) -> bool:
        declaration = getattr(callback, "__func__", callback)
        owner = getattr(callback, "__self__", None)
        return self.matches_binding(declaration, owner)

    def matches_binding(self, declaration: Callable, owner: object | None) -> bool:
        if declaration is not self.declaration:
            return False
        if self.owner is None or self.owner is owner:
            return True
        return isinstance(owner, PluginBase) and owner.recipe is self.owner


type ToolSelector = StrEnum | Callable[..., Any] | ToolReference


class StoredAction(StrEnum):
    stored_type: ClassVar[str]

    def __init_subclass__(cls, *, stored_type: str) -> None:
        super().__init_subclass__()
        cls.stored_type = stored_type


def action_identity(action: StrEnum) -> str:
    kind = type(action)
    if isinstance(action, StoredAction):
        return f"{action.stored_type}:{action.value}"
    return f"{kind.__module__}:{kind.__qualname__}:{action.value}"


def tool_selector(value: ToolSelector) -> StrEnum | ToolReference:
    match value:
        case StrEnum():
            return value
        case str():
            raise DeclarationError("Tool selectors require an action enum member or @tool method")
        case _:
            return tool_reference(value)


def tool_name(value: Callable | ToolReference) -> str:
    return tool_reference(value).name


def tool_reference(value: Callable | ToolReference) -> ToolReference:
    if isinstance(value, ToolReference):
        return value
    declaration = getattr(value, "__func__", value)
    spec = getattr(declaration, "_harnessed_tool", None)
    if spec is None:
        raise DeclarationError("Tool references must point to a @tool method")
    return ToolReference(
        spec.name or getattr(declaration, "__name__", ""),
        declaration,
        getattr(value, "__self__", None),
    )


def call_arguments(
    reference: ToolReference, arguments: dict[str, JSONValue]
) -> dict[str, JSONValue]:
    form = _declared_arguments(reference)
    form.parse(arguments)
    return arguments


def _declared_arguments(reference: ToolReference) -> ToolArguments:
    plan = binding_plan(reference.declaration)
    parameters = list(plan.signature.parameters.values())
    if parameters and parameters[0].name in ("self", "cls"):
        parameters.pop(0)
    signature = plan.signature.replace(parameters=parameters)

    spec = getattr(reference.declaration, "_harnessed_tool", None)
    if spec is None:
        raise DeclarationError("Tool references must point to a @tool method")
    return ToolArguments.from_signature(
        reference.name,
        signature,
        plan.hints,
        injected=plan.dependencies.keys(),
        params=spec.params,
    )
