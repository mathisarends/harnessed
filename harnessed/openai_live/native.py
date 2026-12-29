from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, ValidationError

from harnessed.errors import ProviderError

from .audio import decode_audio
from .video import DelegationVideoDeltaEvent, LiveEventType

if TYPE_CHECKING:
    from openai.resources.live.live import AsyncLiveConnection, AsyncLiveSessionResource
    from openai.resources.live.sideband import AsyncSidebandConnection, AsyncSidebandSessionResource

try:
    from openai.types import live
    from openai.types.live.connect_server_event import SessionInputAudioAppend
    from openai.types.live.server_event import SessionInputAudioAppend as PrimaryInputAudio
except ModuleNotFoundError as error:
    if error.name != "openai":
        raise


class UnknownLiveEvent(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)

    type: str
    event_id: str | None = None


type LiveEvent = (
    live.ConnectServerEvent | live.ServerEvent | DelegationVideoDeltaEvent | UnknownLiveEvent
)
type LiveSocket = AsyncSidebandConnection | AsyncLiveConnection
type SessionResource = AsyncSidebandSessionResource | AsyncLiveSessionResource


@dataclass(frozen=True, slots=True)
class Observers:
    on_event: Callable[[LiveEvent], None] | None = None
    on_raw: Callable[[bytes], None] | None = None
    on_audio: Callable[[bytes], None] | None = None


class LiveReader:
    def __init__(self, observers: Observers) -> None:
        self._observers = observers
        self._received: set[str] = set()

    def __call__(self, socket: LiveSocket, raw: bytes) -> LiveEvent | None:
        try:
            return self._observe(socket, raw)
        except OSError as error:
            raise ProviderError("A Live event observer failed") from error

    def _observe(self, socket: LiveSocket, raw: bytes) -> LiveEvent | None:
        if self._observers.on_raw is not None:
            self._observers.on_raw(raw)
        try:
            event = _decode(socket, raw)
        except ValueError as error:
            raise ProviderError("OpenAI sent an invalid Live event") from error
        if not isinstance(
            event, (live.OutputAudioDeltaEvent, SessionInputAudioAppend, PrimaryInputAudio)
        ):
            event_id = event.event_id
            if event_id is not None:
                if event_id in self._received:
                    return None
                self._received.add(event_id)
        if self._observers.on_event is not None:
            self._observers.on_event(event)
        if isinstance(event, live.OutputAudioDeltaEvent) and self._observers.on_audio is not None:
            chunk = decode_audio(event.delta)
            self._observers.on_audio(chunk)
        return event


def _decode(socket: LiveSocket, raw: bytes) -> LiveEvent:
    event = socket.parse_event(raw)
    if isinstance(event, BaseModel) and (
        not isinstance(event, live.SessionStartedEvent) or event.type == "session.started"
    ):
        return event
    unknown = UnknownLiveEvent.model_validate_json(raw)
    if unknown.type == LiveEventType.VIDEO_DELTA:
        try:
            return DelegationVideoDeltaEvent.model_validate(unknown.model_dump())
        except ValidationError:
            return unknown
    return unknown
