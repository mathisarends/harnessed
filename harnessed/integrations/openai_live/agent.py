from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from typing import TYPE_CHECKING, Any, Protocol

from harnessed.errors import SessionStateError
from harnessed.models import ToolDefinition

from .config import LiveSessionConfig, Voice, VoiceModel
from .connection import LiveConnection, create_client, require_openai
from .delegations import PendingDelegations
from .outbox import VoiceOutbox
from .plugins import EventRelay, SpokenReplies, SpokenRequests, Transcription
from .prompt import ANSWER_INSTRUCTIONS, Announcements, VoiceInstructions
from .runner import VoiceRunner
from .stream import EventFeed, VoiceStream
from .transcript import Transcript

if TYPE_CHECKING:
    from openai import AsyncOpenAI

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
        provider_options: Mapping[str, Any] | None = None,
        client: AsyncOpenAI | None = None,
    ) -> None:
        require_openai()
        options = provider_options if provider_options is not None else {}
        self._agent = agent
        self._client = client
        self._config = LiveSessionConfig.create(options, model=model, voice=voice)
        if isinstance(instructions, str):
            instructions = VoiceInstructions(persona=instructions)
        self._instructions = instructions
        self._answer_instructions = answer_instructions
        self._announcements = announcements

    @asynccontextmanager
    async def stream(
        self, offer: str, *, session: Session | None = None, buffer_size: int = 256
    ) -> AsyncGenerator[VoiceStream]:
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
                prompt = self._instructions.render(_offered_tools(active))
                config = self._config.with_instructions(prompt)
                connection = await LiveConnection.open(client, config, offer=offer)
                runner = VoiceRunner(active, connection, outbox=outbox)
                async with runner.serve(feed):
                    yield VoiceStream(active, feed, sdp_answer=connection.sdp_answer)


def _offered_tools(session: Session) -> tuple[ToolDefinition, ...]:
    return tuple(tool for tool in session.tools.values() if tool.name not in _SKILL_TOOLS)
