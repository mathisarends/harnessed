from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from harnessed.errors import ProviderError

if TYPE_CHECKING:
    from openai.resources.live.sideband import AsyncSidebandConnection

try:
    from openai.types import live
    from openai.types.live.connect_server_event import SessionInputAudioAppend
except ModuleNotFoundError as error:
    if error.name != "openai":
        raise


class UnknownLiveEvent(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)

    type: str
    event_id: str | None = None


type LiveEvent = live.ConnectServerEvent | UnknownLiveEvent


@dataclass(frozen=True, slots=True)
class Observers:
    on_event: Callable[[LiveEvent], None] | None = None
    on_raw: Callable[[bytes], None] | None = None


class LiveReader:
    def __init__(self, observers: Observers) -> None:
        self._observers = observers
        self._received: set[str] = set()

    def __call__(self, socket: AsyncSidebandConnection, raw: bytes) -> LiveEvent | None:
        try:
            return self._observe(socket, raw)
        except OSError as error:
            raise ProviderError("A Live event observer failed") from error

    def _observe(self, socket: AsyncSidebandConnection, raw: bytes) -> LiveEvent | None:
        if self._observers.on_raw is not None:
            self._observers.on_raw(raw)
        try:
            event = _decode(socket, raw)
        except ValueError as error:
            raise ProviderError("OpenAI sent an invalid Live event") from error
        if not isinstance(event, (live.OutputAudioDeltaEvent, SessionInputAudioAppend)):
            event_id = event.event_id
            if event_id is not None:
                if event_id in self._received:
                    return None
                self._received.add(event_id)
        if self._observers.on_event is not None:
            self._observers.on_event(event)
        return event


def _decode(socket: AsyncSidebandConnection, raw: bytes) -> LiveEvent:
    event = socket.parse_event(raw)
    if isinstance(event, live.SessionStartedEvent) and event.type != "session.started":
        return UnknownLiveEvent.model_validate_json(raw)
    return event
