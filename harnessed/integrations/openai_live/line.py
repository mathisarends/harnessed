import asyncio
from enum import StrEnum
from typing import NamedTuple

_CHUNK_LIMIT_BYTES = 1_000
_BREAKS = ("\n", ". ", "! ", "? ", " ")


class ReplyChannel(StrEnum):
    SPOKEN = "spoken"
    SILENT = "silent"


class Reply(NamedTuple):
    channel: ReplyChannel
    text: str
    delegation_id: str | None


class VoiceLine:
    def __init__(self) -> None:
        self._outbox: asyncio.Queue[Reply] = asyncio.Queue()
        self._expected: dict[str, str] = {}

    def expect(self, message_id: str, *, delegation_id: str) -> None:
        self._expected[message_id] = delegation_id

    def claim(self, message_id: str, *, default: str | None) -> str | None:
        return self._expected.pop(message_id, default)

    def speak(self, text: str, *, delegation_id: str | None) -> None:
        self._put(ReplyChannel.SPOKEN, text, delegation_id)

    def inform(self, text: str, *, delegation_id: str | None) -> None:
        self._put(ReplyChannel.SILENT, text, delegation_id)

    async def next(self) -> Reply:
        return await self._outbox.get()

    def _put(self, channel: ReplyChannel, text: str, delegation_id: str | None) -> None:
        rest = text.strip()
        while rest:
            head = _head(rest)
            self._outbox.put_nowait(Reply(channel, head.strip(), delegation_id))
            rest = rest[len(head) :].strip()


def _head(text: str) -> str:
    fitting = text.encode()[:_CHUNK_LIMIT_BYTES].decode(errors="ignore")
    if len(fitting) == len(text):
        return text
    for separator in _BREAKS:
        position = fitting.rfind(separator)
        if position > 0:
            return fitting[: position + len(separator)]
    return fitting
