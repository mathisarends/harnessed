from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import ExitStack
from json import dumps
from typing import TYPE_CHECKING, Any, overload, override

from pydantic import TypeAdapter, ValidationError

from harnessed.errors import ConfigError, SessionFormatError
from harnessed.events import PluginValueChangedEvent
from harnessed.kernel import ServiceView
from harnessed.models import JSONValue, freeze, to_dict

if TYPE_CHECKING:
    from .log import SessionLog

logger = logging.getLogger(__name__)


class PluginValues:
    def __init__(self, log: SessionLog) -> None:
        self._log = log
        self._lock = asyncio.Lock()
        self._unreadable: set[str] = set()

    async def change[T](self, declaration: SessionValue[T], candidate: Callable[[], T]) -> T:
        with ExitStack() as guard:
            await self._lock.acquire()
            guard.callback(self._lock.release)
            raw = declaration.encode(candidate())
            value = declaration.decode(raw)
            await self.commit(declaration.key, raw, on_committed=guard.close)
            return value

    async def commit(
        self, key: str, value: JSONValue, *, on_committed: Callable[[], None] | None = None
    ) -> None:
        event = PluginValueChangedEvent(key, value)
        present, current = self.raw(key)
        if present and current == event.value:
            stored = dumps(to_dict(current), sort_keys=True)
            if stored == dumps(to_dict(event.value), sort_keys=True):
                return
        await self._log.append(event, on_committed=on_committed)

    def raw(self, key: str) -> tuple[bool, JSONValue]:
        values = self._log.plugin_values
        return key in values, values.get(key)

    def unreadable(self, key: str) -> None:
        if key not in self._unreadable:
            self._unreadable.add(key)
            logger.warning(
                "Stored session value %r does not match its declared type; "
                "reading the default until the next write",
                key,
            )


def _value_adapter(schema: Any, *, nullable: bool) -> TypeAdapter[Any]:  # noqa: ANN401 -- Pydantic accepts runtime type expressions.
    if nullable:
        return TypeAdapter(schema | None)
    return TypeAdapter(schema)


class SessionValue[T](ServiceView[PluginValues, "BoundSessionValue[T]"]):
    @overload
    def __init__[V](self: SessionValue[V | None], schema: type[V], *, key: str) -> None: ...

    @overload
    def __init__[V](self: SessionValue[V], schema: type[V], *, key: str, default: V) -> None: ...

    def __init__(self, schema: Any, *, key: str, default: Any = None) -> None:
        super().__init__(PluginValues)
        if not isinstance(key, str) or not key:
            raise ConfigError("SessionValue requires a non-empty key")
        self.key = key
        self._adapter: TypeAdapter[T] = _value_adapter(schema, nullable=default is None)
        self._default = self.encode(default)
        _ = self.decode(self._default)

    @property
    def default(self) -> T:
        return self.decode(self._default)

    def encode(self, value: T) -> JSONValue:
        raw = self._adapter.dump_python(value, mode="json", round_trip=True, warnings="error")
        return freeze(raw)

    def decode(self, raw: JSONValue) -> T:
        payload = dumps(to_dict(raw), allow_nan=False)
        try:
            return self._adapter.validate_json(payload)
        except ValidationError as error:
            raise SessionFormatError(
                f"Stored session value {self.key!r} does not match its declared type"
            ) from error

    @override
    def present(self, service: PluginValues) -> BoundSessionValue[T]:
        return BoundSessionValue(service, self)


class BoundSessionValue[T]:
    def __init__(self, store: PluginValues, declaration: SessionValue[T]) -> None:
        self._store = store
        self._declaration = declaration

    def get(self) -> T:
        present, raw = self._store.raw(self._declaration.key)
        if not present:
            return self._declaration.default
        try:
            return self._declaration.decode(raw)
        except ValueError:
            self._store.unreadable(self._declaration.key)
            return self._declaration.default

    async def set(self, value: T) -> None:
        await self._store.change(self._declaration, lambda: value)

    async def update(self, change: Callable[[T], T]) -> T:
        return await self._store.change(self._declaration, lambda: change(self.get()))
