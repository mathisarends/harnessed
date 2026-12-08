from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType, NoneType, UnionType
from typing import Any, Self, Union, get_args, get_origin

from harnessed.kernel import PluginScope, RegistrationState, Scope, ServiceKey
from harnessed.models import ToolDefinition
from harnessed.models.values import to_dict

from .binding import StateReader, bind_reader, is_asynchronous

type ChoiceSet = Sequence[str] | Mapping[str, str]
type ToolChoices = ChoiceSet | Callable[..., ChoiceSet]

_SUBJECT = "Tool choices method"
_EXPECTS = "the current choices"
_SHAPE = (
    "Tool choices must be a sequence of strings or a mapping from each string to its description"
)
_KEPT = ("title", "description", "default")


@dataclass(frozen=True)
class ParameterChoices:
    """The closed set of values one tool parameter accepts, read when it is needed."""

    name: str
    source: ToolChoices
    nullable: bool
    required: bool
    reader: StateReader | None = None

    @property
    def required_services(self) -> tuple[ServiceKey[Any], ...]:
        if self.reader is None:
            return ()
        return self.reader.required_services

    def bind(self, callback: Callable[..., object], owner: Scope | RegistrationState) -> Self:
        """Bind a choices method to the tool's mount; a fixed set needs no binding."""
        if not callable(self.source):
            return self
        reader = bind_reader(self.source, callback, owner, subject=_SUBJECT, expects=_EXPECTS)
        return replace(self, reader=reader)

    def options(self, scope: Scope | PluginScope) -> Mapping[str, str | None]:
        """Each value offered right now with its description; empty without its services."""
        if self.reader is None:
            return _options(self.source)
        if not self.reader.ready(scope):
            return {}
        current = self.reader.read(scope)
        return _options(current)


def checked_choices(choices: ToolChoices) -> ToolChoices:
    """Validate an annotation's choices and own a read-only snapshot of a fixed set."""
    if callable(choices):
        if is_asynchronous(choices):
            raise TypeError(f"{_SUBJECT}s must be synchronous and return {_EXPECTS}")
        return choices
    _options(choices)
    if isinstance(choices, Mapping):
        return MappingProxyType(dict(choices))
    return tuple(choices)


def accepts_null(annotation: Any, name: str) -> bool:
    """Whether a parameter with choices also takes None; rejects any type but str."""
    if annotation is str:
        return False
    union = get_origin(annotation) in (UnionType, Union)
    if union and set(get_args(annotation)) == {str, NoneType}:
        return True
    raise TypeError(f"Tool parameter {name!r} with choices must be annotated str or str | None")


def offered_definition(
    definition: ToolDefinition,
    choices: Sequence[ParameterChoices],
    scope: Scope | PluginScope,
) -> ToolDefinition | None:
    """The definition with each parameter narrowed to the values offered right now.

    A parameter without values leaves the schema when it has a default. A required
    one leaves the tool with nothing to call it with, so the result is None.
    """
    if not choices:
        return definition
    parameters: dict[str, Any] = to_dict(definition.parameters)
    properties: dict[str, Any] = parameters.get("properties", {})
    for parameter in choices:
        options = parameter.options(scope)
        if options:
            declared = _declared(properties[parameter.name], parameters.get("$defs", {}))
            properties[parameter.name] = _schema(declared, options, nullable=parameter.nullable)
        elif parameter.required:
            return None
        else:
            properties.pop(parameter.name, None)
    return replace(definition, parameters=parameters)


def refused_choice(
    arguments: Mapping[str, object],
    choices: Sequence[ParameterChoices],
    scope: Scope | PluginScope,
) -> str | None:
    """Why a call cannot run: the first supplied value that is not offered right now."""
    for parameter in choices:
        if parameter.name not in arguments:
            continue
        value = arguments[parameter.name]
        if value is None and parameter.nullable:
            continue
        if not isinstance(value, str) or value not in parameter.options(scope):
            return f"Argument {parameter.name!r} must be one of its current choices"
    return None


def _options(choices: object) -> Mapping[str, str | None]:
    """Each value with its description, in the order given; a plain sequence describes none."""
    if isinstance(choices, Mapping):
        described = dict(choices)
        if all(
            isinstance(value, str) and isinstance(text, str) for value, text in described.items()
        ):
            return described
        raise TypeError(_SHAPE)
    plain = isinstance(choices, Sequence) and not isinstance(choices, str | bytes)
    if plain and all(isinstance(value, str) for value in choices):
        return dict.fromkeys(choices)
    raise TypeError(_SHAPE)


def _declared(schema: Mapping[str, Any], definitions: Mapping[str, Any]) -> Mapping[str, Any]:
    """A property with the schema a reusable type alias moved into `$defs` merged back in."""
    reference = schema.get("$ref")
    if not isinstance(reference, str):
        return schema
    target = definitions.get(reference.removeprefix("#/$defs/"), {})
    return {**target, **{key: value for key, value in schema.items() if key != "$ref"}}


def _schema(
    declared: Mapping[str, Any], options: Mapping[str, str | None], *, nullable: bool
) -> dict[str, Any]:
    """The pick-one schema Pydantic writes for a described set of string constants."""
    choice: dict[str, Any] = {"type": "string"}
    if all(description is None for description in options.values()):
        choice["enum"] = list(options)
    else:
        choice["anyOf"] = [
            {"const": value, "description": description} for value, description in options.items()
        ]
    kept = {key: declared[key] for key in _KEPT if key in declared}
    if nullable:
        return {"anyOf": [choice, {"type": "null"}], **kept}
    return {**choice, **kept}
