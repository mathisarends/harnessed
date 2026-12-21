from collections.abc import Callable
from dataclasses import field
from enum import StrEnum
from operator import getitem
from typing import Literal, dataclass_transform

from pydantic.dataclasses import dataclass

from harnessed.errors import ConfigError, DeclarationError
from harnessed.models import VALUE_CONFIG

from .base import RecordedEvent, TransientEvent


@dataclass_transform(frozen_default=True, field_specifiers=(field,))
def event[T: RecordedEvent | TransientEvent](tag: StrEnum) -> Callable[[type[T]], type[T]]:
    if not isinstance(tag, StrEnum):
        raise DeclarationError("An event tag must be a StrEnum member")
    if "." not in tag or not all(tag.split(".")):
        raise ConfigError("An event tag needs nonempty dot-separated components")

    def bind(kind: type[T]) -> type[T]:
        if not issubclass(kind, RecordedEvent | TransientEvent):
            raise DeclarationError("An event must derive from RecordedEvent or TransientEvent")
        fields = kind.__annotations__
        discriminator = "type"
        if discriminator in fields or discriminator in vars(kind):
            raise DeclarationError("The event decorator owns the type discriminator")
        kind.__annotations__ = {**fields, discriminator: getitem(Literal, tag)}
        setattr(kind, discriminator, field(default=tag, kw_only=True))
        return dataclass(frozen=True, slots=True, config=VALUE_CONFIG)(kind)

    return bind
