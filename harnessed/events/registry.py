from collections import Counter
from collections.abc import Iterable
from dataclasses import fields, is_dataclass
from typing import Literal, Self, get_args, get_origin, get_type_hints

from .base import (
    RecordedEvent,
    TransientEvent,
)
from .live import LIVE_EVENT_TYPES
from .unions import SESSION_EVENT_TYPES

type EventClass = type[RecordedEvent | TransientEvent]


class EventRegistry:
    """A session-local event catalog: which class each event tag belongs to.

    Different classes may never share a tag while both are registered. A plugin
    that is unmounted releases its classes, so a new version of the class, such
    as one from a reloaded extension, can take the tag.
    """

    def __init__(self, kinds: Iterable[EventClass] = ()) -> None:
        self._types: dict[str, type] = {**SESSION_EVENT_TYPES, **LIVE_EVENT_TYPES}
        self._builtin_types = frozenset(self._types.values())
        self._registrations_per_class: Counter[EventClass] = Counter()
        self.register(kinds)

    def copy(self) -> Self:
        return type(self)(self._registrations_per_class)

    def register(self, kinds: Iterable[EventClass]) -> None:
        """Add application event classes; nothing is added if one of them is invalid."""
        proposed = dict(self._types)
        added: Counter[EventClass] = Counter()
        for kind in kinds:
            if kind in self._builtin_types:
                continue
            if kind not in self._registrations_per_class and kind not in added:
                tag = self._check(kind)
                if tag in proposed:
                    raise ValueError(f"Duplicate event tag: {tag}")
                proposed[tag] = kind
            added[kind] += 1
        self._types = proposed
        self._registrations_per_class.update(added)

    def release(self, kinds: Iterable[EventClass]) -> None:
        """Undo one registration of each class and free the tags no longer held."""
        for kind in kinds:
            if self._registrations_per_class[kind] == 0:
                continue
            self._registrations_per_class[kind] -= 1
            if self._registrations_per_class[kind] == 0:
                del self._registrations_per_class[kind]
                del self._types[_tag(kind)]

    def kind(self, tag: str) -> type | None:
        """Return the event class registered for ``tag``, if any."""
        return self._types.get(tag)

    def validate(self, event: RecordedEvent | TransientEvent) -> None:
        """Require an instance of the class registered for the event's tag."""
        if self._types.get(event.type) is not type(event):
            raise TypeError("Only registered frozen event instances may be emitted")

    def _check(self, kind: object) -> str:
        if not isinstance(kind, type) or not issubclass(kind, RecordedEvent | TransientEvent):
            raise TypeError("Events must derive from RecordedEvent or TransientEvent")
        parameters = getattr(kind, "__dataclass_params__", None)
        if not is_dataclass(kind) or parameters is None or not parameters.frozen:
            raise TypeError("Custom events must be frozen dataclasses")
        if any(issubclass(kind, builtin) for builtin in self._builtin_types):
            raise TypeError("Custom events must not subclass built-in event kinds")
        tag = _tag(kind)
        if not isinstance(tag, str) or "." not in tag or any(not part for part in tag.split(".")):
            raise ValueError("Custom event tags must be nonempty namespaced strings")
        tag_field = next((item for item in fields(kind) if item.name == "type"), None)
        if tag_field is None or tag_field.default != tag:
            raise ValueError("Event discriminator default must match its Literal tag")
        return tag


def _tag(kind: type) -> str:
    hint = get_type_hints(kind, include_extras=True).get("type")
    if get_origin(hint) is not Literal or len(get_args(hint)) != 1:
        raise TypeError("Custom events require a single Literal type discriminator")
    return get_args(hint)[0]
