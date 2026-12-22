from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Self

from harnessed.models.messages import SystemMessage, UserMessage
from harnessed.models.model import ModelRequest
from harnessed.models.values import JSONValue

if TYPE_CHECKING:
    from pydantic_ai.settings import CacheSetting


@dataclass(frozen=True, slots=True)
class CacheLayout:
    setting: CacheSetting | None
    cache_point: int | None
    reminders: int

    @classmethod
    def of(cls, request: ModelRequest, options: Mapping[str, JSONValue]) -> Self:
        messages = request.messages
        stable = len(messages[: request.stable_messages])
        reminders = len(messages)
        while reminders > stable and isinstance(messages[reminders - 1], SystemMessage):
            reminders -= 1
        if any("cache" in name for name in options):
            return cls(None, None, reminders)
        if reminders == stable:
            return cls(True, None, reminders)
        continues = any(not isinstance(message, SystemMessage) for message in messages[:stable])
        marked = continues and isinstance(messages[stable], UserMessage)
        return cls({"messages": False}, stable if marked else None, reminders)
