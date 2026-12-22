from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict
from pydantic.dataclasses import dataclass as validated_dataclass

from harnessed.errors import ConfigError, DeclarationError
from harnessed.models import JSONMapping, ToolDefinition, ToolKind, freeze

from .references import ToolReference, ToolSelector, tool_selector


class ToolChain(StrEnum):
    CONTINUE = "continue"
    STOP_AFTER = "stop_after"


@validated_dataclass(frozen=True, config=ConfigDict(strict=True, extra="forbid"))
class ToolAnnotations:
    read_only_hint: bool | None = None
    destructive_hint: bool | None = None
    idempotent_hint: bool | None = None
    open_world_hint: bool | None = None


@validated_dataclass(frozen=True, config=ConfigDict(strict=True, extra="forbid"))
class ToolIcon:
    src: str
    mime_type: str | None = None
    sizes: tuple[str, ...] = ()
    theme: Literal["light", "dark"] | None = None


@dataclass(frozen=True, init=False, slots=True)
class ToolPresentation:
    title: str | None
    tags: frozenset[str]
    icons: tuple[ToolIcon, ...]
    annotations: ToolAnnotations | None
    meta: JSONMapping

    def __init__(
        self,
        *,
        title: str | None = None,
        tags: Iterable[str] = (),
        icons: Iterable[ToolIcon] = (),
        annotations: ToolAnnotations | None = None,
        meta: JSONMapping | None = None,
    ) -> None:
        object.__setattr__(self, "title", _presentation_title(title))
        object.__setattr__(self, "tags", _presentation_tags(tags))
        object.__setattr__(self, "icons", _presentation_icons(icons))
        object.__setattr__(self, "annotations", _presentation_annotations(annotations))
        object.__setattr__(self, "meta", _presentation_meta(meta))


def _presentation_title(title: object) -> str | None:
    if title is not None and not isinstance(title, str):
        raise DeclarationError("Tool title must be a string or None")
    return title


def _presentation_tags(tags: Iterable[str]) -> frozenset[str]:
    if isinstance(tags, str):
        raise DeclarationError("Tool tags must be a collection of strings")
    frozen_tags = frozenset(tags)
    if any(not isinstance(tag, str) or not tag for tag in frozen_tags):
        raise DeclarationError("Tool tags must be nonempty strings")
    return frozen_tags


def _presentation_icons(icons: Iterable[ToolIcon]) -> tuple[ToolIcon, ...]:
    frozen_icons = tuple(icons)
    if any(not isinstance(icon, ToolIcon) for icon in frozen_icons):
        raise DeclarationError("Tool icons must be ToolIcon values")
    return frozen_icons


def _presentation_annotations(annotations: object) -> ToolAnnotations | None:
    if annotations is not None and not isinstance(annotations, ToolAnnotations):
        raise DeclarationError("Tool annotations must be ToolAnnotations or None")
    return annotations


def _presentation_meta(meta: object) -> JSONMapping:
    if meta is None:
        return freeze({})
    if not isinstance(meta, Mapping):
        raise DeclarationError("Tool meta must be a JSON object or None")
    return freeze(meta)


@dataclass(frozen=True, slots=True)
class ToolMetadata:
    values: tuple[object, ...] = ()

    def __post_init__(self) -> None:
        values = tuple(self.values)
        _require_distinct_types(values, "Tool metadata requires one value per exact type")
        object.__setattr__(self, "values", values)

    def get[T](self, kind: type[T]) -> T | None:
        for value in self.values:
            if type(value) is kind:
                return cast(T, value)
        return None


@dataclass(frozen=True, slots=True)
class ToolEnvelope:
    values: tuple[BaseModel, ...] = ()

    def __post_init__(self) -> None:
        values = tuple(self.values)
        _require_models(values)
        _require_distinct_types(values, "Tool envelopes require one value per exact type")
        object.__setattr__(self, "values", values)

    def get[T: BaseModel](self, kind: type[T]) -> T | None:
        for value in self.values:
            if type(value) is kind:
                return cast(T, value)
        return None


def _require_models(values: tuple[object, ...]) -> None:
    if any(not isinstance(value, BaseModel) for value in values):
        raise DeclarationError("Tool envelope values must be Pydantic models")


def _require_distinct_types(values: tuple[object, ...], message: str) -> None:
    kinds = [type(value) for value in values]
    if len(set(kinds)) != len(kinds):
        raise ConfigError(message)


@dataclass(frozen=True, slots=True)
class ToolInfo:
    definition: ToolDefinition
    metadata: ToolMetadata
    readonly: bool
    parallel: bool
    chain: ToolChain
    presentation: ToolPresentation = ToolPresentation()
    idempotent: bool = field(default=False, kw_only=True)
    action: StrEnum | None = field(default=None, kw_only=True)
    envelope: tuple[type[BaseModel], ...] = field(default=(), kw_only=True)
    callback: Callable[..., object] | None = field(
        default=None, kw_only=True, repr=False, compare=False
    )

    @property
    def dispatches(self) -> bool:
        return self.definition.kind is ToolKind.DISPATCH

    @property
    def retryable(self) -> bool:
        return self.readonly or self.idempotent or self.dispatches

    def matches(self, selector: ToolSelector) -> bool:
        selected = tool_selector(selector)
        if isinstance(selected, ToolReference):
            return self.callback is not None and selected.matches(self.callback)
        return selected is self.action
