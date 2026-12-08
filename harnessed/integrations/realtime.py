"""Realtime speech models as a session's model, through PydanticAI's realtime API.

Install the ``realtime`` extra. The provider keeps the conversation and speaks
the replies; the session keeps the record. A step delivers the messages the
provider lacks and records its response, so the loop, tools, approvals and
events work as they do with any model.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from harnessed.errors import SessionClosed, SessionStateError
from harnessed.events import TransientEvent
from harnessed.kernel import PluginScope, PluginState, hook, needs
from harnessed.models import (
    GenerationSettings,
    Model,
    ModelInfo,
    ModelRequest,
    ModelResponse,
    ModelStream,
    Role,
    SystemMessage,
    UserMessage,
)
from harnessed.models.pydantic_ai import PydanticAIRealtime, RealtimeLink
from harnessed.prompts import SystemPromptStore
from harnessed.runtime.hooks import SessionOpened
from harnessed.runtime.plugin import Plugin
from harnessed.sessions import SessionContext

logger = logging.getLogger(__name__)


class RealtimeEventKind(StrEnum):
    SPEECH_STARTED = "realtime.speech_started"


@dataclass(frozen=True, slots=True)
class SpeechStartedEvent(TransientEvent):
    """The provider heard the user start speaking, so playback should stop."""

    type: Literal[RealtimeEventKind.SPEECH_STARTED] = field(
        default=RealtimeEventKind.SPEECH_STARTED, kw_only=True
    )


class Realtime(Plugin, slot="model", provides=Model):
    """Fill the model slot with a realtime speech model.

    Each session holds one live provider connection. It opens on the first step
    or the first ``send_audio()``, seeded with the session's history, and opens
    again when the instructions or tools change or compaction rewrites history.

    Speech becomes user messages: once a spoken turn's transcript is final, it
    starts a turn, or steers the running one, and the provider's spoken reply
    is the step's response. ``audio()`` yields the reply audio, and
    ``SpeechStartedEvent`` tells the application to stop playing it.

    The model refuses one-off requests, so give compaction its own text model.
    Turns with an output type, and images in user messages, are not supported.
    """

    events = (SpeechStartedEvent,)
    prompt = needs(SystemPromptStore)
    _connection = PluginState[RealtimeLink | None](lambda: None)
    _session = PluginState[SessionContext | None](lambda: None)

    def __init__(self, model: str | PydanticAIRealtime) -> None:
        super().__init__()
        self.model = model if isinstance(model, PydanticAIRealtime) else PydanticAIRealtime(model)

    def __repr__(self) -> str:
        return f"Realtime({self.model.info.provider}:{self.model.info.name})"

    @property
    def info(self) -> ModelInfo:
        return self.model.info

    @property
    def settings(self) -> GenerationSettings:
        return _NO_SETTINGS

    @property
    def connected(self) -> bool:
        """Whether the session holds a live provider connection."""
        return self._link().connected

    @property
    def input_sample_rate(self) -> int:
        """Sample rate, in Hz, of the mono PCM16 audio ``send_audio()`` takes."""
        return self.model.input_sample_rate

    @property
    def output_sample_rate(self) -> int:
        """Sample rate, in Hz, of the mono PCM16 audio ``audio()`` yields."""
        return self.model.output_sample_rate

    async def setup(self, scope: PluginScope) -> None:
        self._connection = await scope.enter(self.model.link())

    @hook(SessionOpened)
    async def attach(self, event: SessionOpened) -> None:
        """Turn what the provider hears into input of the opened session."""
        self._session = event.session
        self._link().listen(_SessionInput(event.session))

    async def request(self, request: ModelRequest) -> ModelResponse:
        return await self._link().request(request)

    def stream(self, request: ModelRequest) -> AbstractAsyncContextManager[ModelStream]:
        return self._link().stream(request)

    async def send_audio(self, chunk: bytes) -> None:
        """Send microphone audio, mono PCM16 at ``input_sample_rate``.

        The provider detects the turns in it. The first chunk connects the
        session if no step has yet.
        """
        link = self._link()
        if not link.connected:
            seed = await self._seed()
            await link.open(seed)
        await link.send_audio(chunk)

    def audio(self) -> AsyncIterator[bytes]:
        """Yield the spoken replies, mono PCM16 at ``output_sample_rate``.

        Audio is kept from the first call on; the session has one reader.
        """
        return self._link().audio()

    async def interrupt(self, *, played_ms: int | None = None) -> None:
        """Stop the reply and drop its unread audio.

        ``played_ms`` tells the provider how much of the reply the user heard,
        so its conversation keeps only that. The session's record keeps the
        whole reply.
        """
        await self._link().interrupt(played_ms=played_ms)

    def _link(self) -> RealtimeLink:
        link = self._connection
        if link is None:
            raise SessionStateError("Realtime is available on a session's plugin, not its recipe")
        return link

    async def _seed(self) -> ModelRequest:
        """The conversation the session's next step would open with."""
        session = self._session
        if session is None:
            raise SessionStateError("Realtime connects once its session has opened")
        messages = session.messages
        if not messages or messages[0].role != Role.SYSTEM:
            prompt = await self.prompt.render()
            messages = (SystemMessage(prompt), *messages)
        return ModelRequest(messages, tuple(session.tools.values()))


class _SessionInput:
    """Deliver what the provider hears to the session."""

    def __init__(self, session: SessionContext) -> None:
        self._session = session
        self._inbox = session.inbox

    async def heard(self, message: UserMessage) -> None:
        try:
            await self._inbox.steer(message)
        except SessionClosed:
            logger.debug("Dropped a spoken turn heard after the session closed")

    async def speech_started(self) -> None:
        try:
            await self._session.emit(SpeechStartedEvent())
        except SessionClosed:
            logger.debug("Dropped a speech start heard after the session closed")


_NO_SETTINGS = GenerationSettings()

__all__ = ["Realtime", "RealtimeEventKind", "SpeechStartedEvent"]
