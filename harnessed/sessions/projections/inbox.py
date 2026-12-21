from collections.abc import Iterable
from dataclasses import dataclass
from typing import Self

from harnessed.errors import ConfigError, RecordError
from harnessed.events import (
    InboxAddedEvent,
    InboxRemovedEvent,
    InboxTarget,
    MessageAppendedEvent,
    RecordedEvent,
    UserMessageEvent,
)


@dataclass(frozen=True, init=False, slots=True)
class Inbox:
    pending: tuple[InboxAddedEvent, ...]

    @classmethod
    def from_pending(cls, pending: Iterable[InboxAddedEvent]) -> Self:
        snapshot = object.__new__(cls)
        object.__setattr__(snapshot, "pending", tuple(pending))
        return snapshot

    def __init__(self, events: Iterable[RecordedEvent]) -> None:
        object.__setattr__(self, "pending", _replay_pending(events))

    @property
    def next_turn(self) -> tuple[InboxAddedEvent, ...]:
        return tuple(item for item in self.pending if item.target == InboxTarget.NEXT_TURN)

    @property
    def next_step(self) -> tuple[InboxAddedEvent, ...]:
        return tuple(item for item in self.pending if item.target == InboxTarget.NEXT_STEP)

    @property
    def has_wakeup(self) -> bool:
        return bool(self.pending)

    @property
    def has_step_wakeup(self) -> bool:
        return bool(self.next_step)

    def for_step(self, step: int) -> tuple[InboxAddedEvent, ...]:
        if type(step) is not int or step < 1:
            raise ConfigError("Step numbers start at one")
        return (*self.next_turn[:1], *self.next_step) if step == 1 else self.next_step


def _replay_pending(events: Iterable[RecordedEvent]) -> tuple[InboxAddedEvent, ...]:
    pending: dict[str, InboxAddedEvent] = {}
    for event in events:
        match event:
            case InboxAddedEvent():
                if event.message.id in pending:
                    raise RecordError(f"Duplicate pending message id: {event.message.id}")
                pending[event.message.id] = event
            case InboxRemovedEvent():
                if event.message_id not in pending:
                    raise RecordError(f"Removing unknown inbox message: {event.message_id}")
                del pending[event.message_id]
            case UserMessageEvent() | MessageAppendedEvent():
                pending.pop(event.message.id, None)
    return tuple(pending.values())


class InboxProjection:
    def __init__(self) -> None:
        self._pending: dict[str, InboxAddedEvent] = {}
        self._step_pending: set[str] = set()
        self._snapshot: Inbox | None = Inbox(())

    @property
    def snapshot(self) -> Inbox:
        if self._snapshot is None:
            self._snapshot = Inbox.from_pending(self._pending.values())
        return self._snapshot

    @property
    def pending(self) -> tuple[InboxAddedEvent, ...]:
        return tuple(self._pending.values())

    @property
    def has_wakeup(self) -> bool:
        return bool(self._pending)

    @property
    def has_step_wakeup(self) -> bool:
        return bool(self._step_pending)

    def get(self, message_id: str) -> InboxAddedEvent | None:
        return self._pending.get(message_id)

    def queued(self, message_id: str) -> bool:
        return message_id in self._pending

    def validate(self, event: RecordedEvent) -> None:
        match event:
            case InboxAddedEvent() if event.message.id in self._pending:
                raise RecordError(f"Duplicate pending message id: {event.message.id}")
            case InboxRemovedEvent() if event.message_id not in self._pending:
                raise RecordError(f"Removing unknown inbox message: {event.message_id}")
            case _:
                pass

    def apply(self, event: RecordedEvent) -> None:
        match event:
            case InboxAddedEvent():
                self._pending[event.message.id] = event
                if event.target == InboxTarget.NEXT_STEP:
                    self._step_pending.add(event.message.id)
                self._snapshot = None
            case InboxRemovedEvent():
                del self._pending[event.message_id]
                self._step_pending.discard(event.message_id)
                self._snapshot = None
            case UserMessageEvent() | MessageAppendedEvent():
                if self._pending.pop(event.message.id, None) is not None:
                    self._step_pending.discard(event.message.id)
                    self._snapshot = None
