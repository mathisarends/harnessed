from __future__ import annotations

from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from typing import TYPE_CHECKING, NamedTuple, Protocol

from harnessed.errors import SessionStateError
from harnessed.models import ToolDefinition

from .audio import select_format
from .config import LiveSessionConfig, Voice, VoiceModel, VoiceOptions
from .connection import LiveConnection
from .control import LiveControl
from .delegations import PendingDelegations
from .native import LiveEvent, LiveReader, Observers
from .outbox import VoiceOutbox
from .plugins import EventRelay, SpokenReplies, SpokenRequests, Transcription
from .primary import Primary
from .prompt import ANSWER_INSTRUCTIONS, Announcements, VoiceInstructions
from .replay import ReplayHistory
from .runner import VoiceRunner
from .stream import EventFeed, SocketVoiceStream, VoiceConversation, VoiceStream
from .transcript import Transcript
from .transports import Sideband, create_client, create_webrtc, require_openai

if TYPE_CHECKING:
    from openai import AsyncOpenAI
    from openai.types.live import AudioFormatParam

    from harnessed.runtime.session import Session

_SKILL_TOOLS = frozenset({"load_skill", "read_skill_file"})


class SessionFactory(Protocol):
    def session(self) -> AbstractAsyncContextManager[Session]:
        """Open a fresh session that lasts for one conversation."""
        ...


class VoiceAgent:
    def __init__(
        self,
        agent: SessionFactory,
        *,
        model: VoiceModel | str = VoiceModel.GPT_LIVE_1_2,
        voice: Voice | str = Voice.MARIN,
        instructions: VoiceInstructions | str = VoiceInstructions(),
        answer_instructions: str = ANSWER_INSTRUCTIONS,
        announcements: Announcements = Announcements(),
        provider_options: VoiceOptions | Mapping[str, object] | None = None,
        client: AsyncOpenAI | None = None,
    ) -> None:
        require_openai()
        if provider_options is None:
            provider_options = {}
        self._agent = agent
        self._client = client
        self._config = LiveSessionConfig.create(provider_options, model=model, voice=voice)
        if isinstance(instructions, str):
            instructions = VoiceInstructions(persona=instructions)
        self._instructions = instructions
        self._answer_instructions = answer_instructions
        self._announcements = announcements
        self._history = ReplayHistory()

    @asynccontextmanager
    async def stream(
        self,
        offer: str,
        *,
        session: Session | None = None,
        buffer_size: int = 256,
        on_event: Callable[[LiveEvent], None] | None = None,
        on_raw: Callable[[bytes], None] | None = None,
    ) -> AsyncGenerator[VoiceStream]:
        reader = LiveReader(Observers(on_event, on_raw))
        async with self._mount(session, buffer_size) as mounted:
            config = mounted.configure(self._config, self._instructions)
            created = await create_webrtc(mounted.client, config, offer)
            sideband = Sideband(mounted.client, created.session.id, owned=True)
            async with mounted.serve(sideband, reader):
                yield VoiceStream(
                    mounted.session,
                    mounted.feed,
                    sdp_answer=created.transport.sdp,
                    live=sideband.control,
                )

    @asynccontextmanager
    async def websocket(
        self,
        *,
        on_audio: Callable[[bytes], None],
        audio_format: AudioFormatParam | None = None,
        session: Session | None = None,
        buffer_size: int = 256,
        on_event: Callable[[LiveEvent], None] | None = None,
        on_raw: Callable[[bytes], None] | None = None,
    ) -> AsyncGenerator[SocketVoiceStream]:
        selected = select_format(audio_format)
        reader = LiveReader(Observers(on_event, on_raw, on_audio))
        async with self._mount(session, buffer_size) as mounted:
            config = mounted.configure(self._config, self._instructions)
            async with (
                Primary.open(
                    mounted.client, config, reader=reader, audio_format=selected
                ) as primary,
                mounted.serve(primary, reader),
            ):
                yield SocketVoiceStream(
                    mounted.session, mounted.feed, started=primary.started, live=primary.control
                )

    @asynccontextmanager
    async def attach(
        self,
        session_id: str,
        *,
        session: Session | None = None,
        buffer_size: int = 256,
        on_event: Callable[[LiveEvent], None] | None = None,
        on_raw: Callable[[bytes], None] | None = None,
    ) -> AsyncGenerator[VoiceConversation[LiveControl]]:
        reader = LiveReader(Observers(on_event, on_raw))
        async with self._mount(session, buffer_size) as mounted:
            sideband = Sideband(mounted.client, session_id, owned=False)
            stream = VoiceConversation(mounted.session, mounted.feed, live=sideband.control)
            async with mounted.serve(sideband, reader):
                await sideband.sender.wait_ready()
                if not sideband.sender.attached:
                    await stream.result()
                yield stream

    @asynccontextmanager
    async def _mount(self, session: Session | None, buffer_size: int) -> AsyncGenerator[_Mounted]:
        opening = self._agent.session() if session is None else nullcontext(session)
        connecting = create_client() if self._client is None else nullcontext(self._client)
        transcript = Transcript()
        feed = EventFeed(transcript, buffer_size=buffer_size)
        outbox = VoiceOutbox()
        delegations = PendingDelegations()
        async with (
            opening as active,
            connecting as client,
            active.mount(Transcription(transcript)),
        ):
            if len(active.scope.active_plugins(Transcription)) > 1:
                raise SessionStateError("This session already has a voice conversation")
            async with (
                active.mount(EventRelay(feed)),
                active.mount(
                    SpokenRequests(
                        outbox,
                        delegations,
                        transcript,
                        answer_instructions=self._answer_instructions,
                        announcements=self._announcements,
                    )
                ),
                active.mount(SpokenReplies(outbox, delegations, self._announcements)),
                active.approvals.responder(),
            ):
                yield _Mounted(active, client, feed, outbox, self._history)


class _Mounted(NamedTuple):
    session: Session
    client: AsyncOpenAI
    feed: EventFeed
    outbox: VoiceOutbox
    history: ReplayHistory

    def configure(
        self, config: LiveSessionConfig, instructions: VoiceInstructions
    ) -> LiveSessionConfig:
        prompt = instructions.render(_offered_tools(self.session))
        return config.with_instructions(prompt)

    @asynccontextmanager
    async def serve(
        self, transport: Sideband | Primary, reader: LiveReader
    ) -> AsyncGenerator[None]:
        with self.history.open(transport.sender.session_id, owned=transport.owned) as submitted:
            connection = LiveConnection(transport, reader, submitted=submitted)
            runner = VoiceRunner(self.session, connection, outbox=self.outbox)
            async with runner.serve(self.feed):
                yield


def _offered_tools(session: Session) -> tuple[ToolDefinition, ...]:
    return tuple(tool for tool in session.tools.values() if tool.name not in _SKILL_TOOLS)
