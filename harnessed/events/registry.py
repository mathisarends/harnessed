from collections import Counter
from collections.abc import Iterable
from dataclasses import fields, is_dataclass
from typing import Literal, Self, get_args, get_origin, get_type_hints

from harnessed.errors import ConfigError, DeclarationError

from .base import (
    RecordedEvent,
    TransientEvent,
)
from .kinds import EventKind
from .live import LIVE_EVENT_TYPES
from .unions import SESSION_EVENT_TYPES

type EventClass = type[RecordedEvent | TransientEvent]


class EventRegistry:
    def __init__(self, kinds: Iterable[EventClass] = ()) -> None:
        self._types: dict[str, type] = {**SESSION_EVENT_TYPES, **LIVE_EVENT_TYPES}
        self._builtin_types = frozenset(self._types.values())
        self._registrations_per_class: Counter[EventClass] = Counter()
        self.register(kinds)

    def copy(self) -> Self:
        return type(self)(self._registrations_per_class)

    def register(self, kinds: Iterable[EventClass]) -> None:
        proposed = dict(self._types)
        added: Counter[EventClass] = Counter()
        for kind in kinds:
            if kind in self._builtin_types:
                continue
            if kind not in self._registrations_per_class and kind not in added:
                tag = self._check(kind)
                if tag in proposed or tag == EventKind.RUN_RESULT:
                    raise ConfigError(f"Duplicate event tag: {tag}")
                proposed[tag] = kind
            added[kind] += 1
        self._types = proposed
        self._registrations_per_class.update(added)

    def release(self, kinds: Iterable[EventClass]) -> None:
        for kind in kinds:
            if self._registrations_per_class[kind] == 0:
                continue
            self._registrations_per_class[kind] -= 1
            if self._registrations_per_class[kind] == 0:
                del self._registrations_per_class[kind]
                del self._types[_tag(kind)]

    def kind(self, tag: str) -> type | None:
        return self._types.get(tag)

    def validate(self, event: RecordedEvent | TransientEvent) -> None:
        if self._types.get(event.type) is not type(event):
            raise DeclarationError("Only registered frozen event instances may be emitted")

    def _check(self, kind: object) -> str:
        if not isinstance(kind, type) or not issubclass(kind, RecordedEvent | TransientEvent):
            raise DeclarationError("Events must derive from RecordedEvent or TransientEvent")
        parameters = getattr(kind, "__dataclass_params__", None)
        if not is_dataclass(kind) or parameters is None or not parameters.frozen:
            raise DeclarationError("Custom events must be frozen dataclasses")
        if any(issubclass(kind, builtin) for builtin in self._builtin_types):
            raise DeclarationError("Custom events must not subclass built-in event kinds")
        tag = _tag(kind)
        if not isinstance(tag, str) or "." not in tag or any(not part for part in tag.split(".")):
            raise ConfigError("Custom event tags must be nonempty namespaced strings")
        tag_field = next((item for item in fields(kind) if item.name == "type"), None)
        if tag_field is None or tag_field.default != tag:
            raise ConfigError("Event discriminator default must match its Literal tag")
        return tag


def _tag(kind: type) -> str:
    hint = get_type_hints(kind, include_extras=True).get("type")
    if get_origin(hint) is not Literal or len(get_args(hint)) != 1:
        raise DeclarationError("Custom events require a single Literal type discriminator")
    return get_args(hint)[0]
