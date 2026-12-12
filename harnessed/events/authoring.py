from collections.abc import Callable
from dataclasses import field
from enum import StrEnum
from operator import getitem
from typing import Literal, dataclass_transform

from pydantic.dataclasses import dataclass

from harnessed.models.values import VALUE_CONFIG

from .base import DurableEvent, TransientEvent


@dataclass_transform(frozen_default=True, field_specifiers=(field,))
def event[T: DurableEvent | TransientEvent](tag: StrEnum) -> Callable[[type[T]], type[T]]:
    """Define a frozen plugin event with a stable, namespaced discriminator.

    Place the decorated class in Plugin.emits to register it for a session.
    The Python class and plugin names can change independently of the tag.
    """
    if not isinstance(tag, StrEnum):
        raise TypeError("An event tag must be a StrEnum member")
    if "." not in tag or not all(tag.split(".")):
        raise ValueError("An event tag needs nonempty dot-separated components")

    def bind(kind: type[T]) -> type[T]:
        if not issubclass(kind, DurableEvent | TransientEvent):
            raise TypeError("An event must derive from DurableEvent or TransientEvent")
        fields = kind.__annotations__
        discriminator = "type"
        if discriminator in fields or discriminator in vars(kind):
            raise TypeError("The event decorator owns the type discriminator")
        # A discriminated Pydantic union needs the specific enum member, not the enum type.
        kind.__annotations__ = {**fields, discriminator: getitem(Literal, tag)}
        setattr(kind, discriminator, field(default=tag, kw_only=True))
        return dataclass(frozen=True, slots=True, config=VALUE_CONFIG)(kind)

    return bind
