from collections.abc import AsyncIterator

from harnessed.events import RecordedEvent, TransientEvent
from harnessed.events.deltas import coalesce_deltas

from .buffering import EventBuffer


class LogObservers:
    """Fan acknowledged records, and optionally live notifications, out to subscribers.

    A subscriber whose bounded buffer overflows is dropped; finishing ends every
    subscription and rejects new ones.
    """

    def __init__(self) -> None:
        self._queues: dict[EventBuffer[RecordedEvent | TransientEvent | None], bool] = {}
        self._finished = False

    def __len__(self) -> int:
        return len(self._queues)

    async def subscribe(
        self, *, transient: bool, buffer_size: int
    ) -> AsyncIterator[RecordedEvent | TransientEvent]:
        if self._finished:
            return
        queue: EventBuffer[RecordedEvent | TransientEvent | None] = EventBuffer(
            buffer_size, merge=coalesce_deltas
        )
        self._queues[queue] = transient
        try:
            while (event := await queue.get()) is not None:
                yield event
        finally:
            self._queues.pop(queue, None)

    def notify(self, event: RecordedEvent | TransientEvent) -> None:
        for queue, transient in tuple(self._queues.items()):
            if (isinstance(event, RecordedEvent) or transient) and not queue.put(event):
                self._queues.pop(queue, None)

    def finish(self) -> None:
        self._finished = True
        for queue in tuple(self._queues):
            queue.put(None)
