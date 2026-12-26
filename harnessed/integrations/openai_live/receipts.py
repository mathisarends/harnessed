from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING
from uuid import uuid4
from weakref import WeakValueDictionary

from harnessed.errors import SessionClosed

from .errors import LiveCommandError

if TYPE_CHECKING:
    from openai.types.live import ErrorEvent


class LiveReceipt[Ack]:
    def __init__(self) -> None:
        self.event_id = uuid4().hex
        self._result: asyncio.Future[Ack | Exception] = asyncio.get_running_loop().create_future()

    def done(self) -> bool:
        return self._result.done()

    async def wait(self, *, timeout_seconds: float) -> Ack:
        async with asyncio.timeout(timeout_seconds):
            outcome = await asyncio.shield(self._result)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class Receipts:
    def __init__(self) -> None:
        self._waiting: WeakValueDictionary[str, Callable[[object], bool]] = WeakValueDictionary()

    def expect[Ack](self, kind: type[Ack]) -> LiveReceipt[Ack]:
        pending = _Pending(kind)
        self._waiting[pending.event_id] = pending
        return pending

    def reject(self, event: ErrorEvent) -> str | None:
        client_event_id = event.error.client_event_id
        if client_event_id is None:
            client_event_id = event.client_event_id
        self.accept(client_event_id, LiveCommandError(event))
        return client_event_id

    def accept(self, client_event_id: str | None, event: object) -> None:
        if client_event_id is None:
            return
        pending = self._waiting.get(client_event_id)
        if pending is not None and pending(event):
            del self._waiting[client_event_id]

    def finish(self) -> None:
        while self._waiting:
            _, pending = self._waiting.popitem()
            pending(SessionClosed("The voice conversation ended before confirmation"))


class _Pending[Ack](LiveReceipt[Ack]):
    def __init__(self, kind: type[Ack]) -> None:
        super().__init__()
        self._kind = kind

    def __call__(self, event: object) -> bool:
        if isinstance(event, (Exception, self._kind)):
            self._result.set_result(event)
            return True
        return False
