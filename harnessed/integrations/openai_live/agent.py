from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from typing import TYPE_CHECKING, Any, Protocol

from harnessed.errors import ConfigError, SessionStateError

from .call import CallFeed, VoiceCall
from .connection import LiveConnection, create_client, require_openai
from .driver import CallDriver
from .line import VoiceLine
from .plugins import CallStream, SpokenReplies, SpokenRequests, Transcription
from .prompt import DEFAULT_PERSONA, voice_instructions
from .transcript import Transcript

if TYPE_CHECKING:
    from openai import AsyncOpenAI
    from openai.types.live import MediaSessionConfigParam

    from harnessed.runtime.session import Session

_OWNED_OPTIONS = frozenset({"model", "instructions", "delegation"})


class SessionFactory(Protocol):
    def session(self) -> AbstractAsyncContextManager[Session]:
        """Open a fresh session that lasts for one call."""
        ...


class VoiceAgent:
    def __init__(
        self,
        agent: SessionFactory,
        *,
        model: str = "gpt-live-1.2",
        voice: str = "marin",
        instructions: str = DEFAULT_PERSONA,
        provider_options: Mapping[str, Any] | None = None,
        client: AsyncOpenAI | None = None,
    ) -> None:
        require_openai()
        options = dict(provider_options) if provider_options is not None else {}
        owned = sorted(_OWNED_OPTIONS & options.keys())
        if owned:
            raise ConfigError(f"VoiceAgent sets these options itself: {', '.join(owned)}")
        self._agent = agent
        self._model = model
        self._voice = voice
        self._instructions = instructions
        self._provider_options = options
        self._client = client

    @asynccontextmanager
    async def stream(
        self, offer: str, *, session: Session | None = None, buffer_size: int = 256
    ) -> AsyncGenerator[VoiceCall]:
        opening = self._agent.session() if session is None else nullcontext(session)
        connecting = create_client() if self._client is None else nullcontext(self._client)
        transcript = Transcript()
        feed = CallFeed(transcript, buffer_size=buffer_size)
        line = VoiceLine()
        async with (
            opening as active,
            connecting as client,
            active.mount(Transcription(transcript)),
        ):
            if len(active.scope.active_plugins(Transcription)) > 1:
                raise SessionStateError("This session already has a voice call")
            async with (
                active.mount(CallStream(feed)),
                active.mount(SpokenRequests(line, transcript)),
                active.mount(SpokenReplies(line)),
                active.approvals.responder(),
            ):
                config = self._configuration(active)
                connection = await LiveConnection.open(client, config, offer=offer)
                driver = CallDriver(active, connection, line=line)
                async with driver.serve(feed):
                    yield VoiceCall(active, feed, answer=connection.answer)

    def _configuration(self, session: Session) -> MediaSessionConfigParam:
        config: MediaSessionConfigParam = {
            "audio": {"output": {"voice": self._voice}},
            "client": {"data_channel": {"allowed_client_events": [], "allowed_server_events": []}},
            **self._provider_options,
            "model": self._model,
            "instructions": voice_instructions(self._instructions, session.tools.values()),
            "delegation": {"type": "client"},
        }
        return config
