from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Callable
from typing import TYPE_CHECKING, NamedTuple
from uuid import uuid4
from weakref import WeakValueDictionary

from harnessed.errors import SessionClosed

from .errors import LiveCommandError
from .events import VoiceDeliveryFailedEvent
from .outbox import Reply, ReplyChannel

if TYPE_CHECKING:
    from openai.types.live import ErrorEvent

_AUTOMATIC_LIMIT = 256


class _Automatic(NamedTuple):
    receipt: Callable[[object], bool]
    channel: ReplyChannel
    delegation_id: str | None


class LiveReceipt[Ack]:
    def __init__(self) -> None:
        self.event_id = uuid4().hex
        self._result: asyncio.Future[Ack | Exception] = asyncio.get_running_loop().create_future()

    def done(self) -> bool:
        return self._result.done()

    async def wait(self, *, timeout_seconds: float | None) -> Ack:
        async with asyncio.timeout(timeout_seconds):
            outcome = await asyncio.shield(self._result)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class Receipts:
    def __init__(self) -> None:
        self._waiting: WeakValueDictionary[str, Callable[[object], bool]] = WeakValueDictionary()
        self._automatic: OrderedDict[str, _Automatic] = OrderedDict()

    def expect[Ack](self, kind: type[Ack], *, reply: Reply | None = None) -> LiveReceipt[Ack]:
        pending = _Pending(kind)
        self._waiting[pending.event_id] = pending
        if reply is not None:
            delivery = _Automatic(pending, reply.channel, reply.delegation_id)
            self._automatic[pending.event_id] = delivery
            if len(self._automatic) > _AUTOMATIC_LIMIT:
                self._automatic.popitem(last=False)
        return pending

    def reject(
        self, client_event_id: str | None, event: ErrorEvent
    ) -> VoiceDeliveryFailedEvent | None:
        if client_event_id is None:
            return None
        delivery = self._automatic.get(client_event_id)
        self.accept(client_event_id, LiveCommandError(event))
        if delivery is None:
            return None
        return VoiceDeliveryFailedEvent(
            channel=delivery.channel,
            delegation_id=delivery.delegation_id,
            client_event_id=client_event_id,
            code=event.error.code,
            message=event.error.message,
        )

    def accept(self, client_event_id: str | None, event: object) -> None:
        if client_event_id is None:
            return
        pending = self._waiting.get(client_event_id)
        if pending is not None and pending(event):
            del self._waiting[client_event_id]
            self._automatic.pop(client_event_id, None)

    def finish(self) -> None:
        self._automatic.clear()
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
