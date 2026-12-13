from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import ClassVar, Literal, override

from harnessed.errors import ConfigError, ProviderError, SessionStateError
from harnessed.events import TransientEvent
from harnessed.kernel import PluginScope, PluginState, needs
from harnessed.models import (
    ModelRequest,
    ModelResponse,
    RealtimeConnection,
    RealtimeModel,
    Role,
    SystemMessage,
    UserMessage,
)
from harnessed.models.pydantic_ai import PydanticAIRealtime
from harnessed.prompts import SystemPromptStore
from harnessed.runtime.loop import ActiveTurn, Loop
from harnessed.runtime.options import StepSettings
from harnessed.runtime.session import Turns
from harnessed.sessions import SessionContext


class RealtimeEventKind(StrEnum):
    SPEECH_STARTED = "realtime.speech_started"


@dataclass(frozen=True, slots=True)
class SpeechStartedEvent(TransientEvent):
    """The provider detected speech. The player can discard buffered output."""

    type: Literal[RealtimeEventKind.SPEECH_STARTED] = field(
        default=RealtimeEventKind.SPEECH_STARTED, kw_only=True
    )


class RealtimeLoop(Loop):
    """Drive typed and spoken turns over one session-owned channel.

    Read the activated loop with ``session.plugin(RealtimeLoop)`` for microphone
    input and playback. The connection keeps listening during tool approvals.
    """

    requires_model: ClassVar[bool] = False
    emits = (SpeechStartedEvent,)
    _prompt = needs(SystemPromptStore)
    _context = needs(SessionContext)
    _turns = needs(Turns)
    _link = PluginState[RealtimeConnection | None](lambda: None)
    _active = PluginState[ActiveTurn | None](lambda: None)
    _pending = PluginState[set[str]](set)

    def __init__(self, model: str | RealtimeModel, *, settings: StepSettings | None = None) -> None:
        super().__init__()
        self.model = PydanticAIRealtime(model) if isinstance(model, str) else model
        self._settings = settings if settings is not None else StepSettings()

    def __repr__(self) -> str:
        return f"RealtimeLoop({self.model.info.name!r})"

    @property
    @override
    def step_settings(self) -> StepSettings:
        return self._settings

    @property
    def connected(self) -> bool:
        return self._channel().connected

    @property
    def input_sample_rate(self) -> int:
        """Microphone sample rate in Hz."""
        return self.model.input_sample_rate

    @property
    def output_sample_rate(self) -> int:
        """Playback sample rate in Hz."""
        return self.model.output_sample_rate

    @override
    async def setup(self, scope: PluginScope) -> None:
        self._link = await scope.enter(self.model.connect(self))

    @override
    async def run_turn(self, turn: ActiveTurn) -> None:
        start = await turn.start()
        if start.output_schema is not None:
            raise ConfigError("Realtime turns require speech output. Omit the output type.")
        self._active = turn
        try:
            while not turn.ended:
                step = await turn.exchange(self.model.info, self._respond)
                if step is None:
                    break
                if not self._pending and await turn.may_stop():
                    await turn.end()
        finally:
            self._active = None
            if self._pending or not turn.ended:
                self._pending.clear()
                await self._channel().reset()

    async def send_audio(self, chunk: bytes) -> None:
        """Feed mono PCM16 to the channel, opening it lazily for speech-first sessions."""
        link = self._channel()
        if not link.connected:
            messages = self._context.messages
            if messages and messages[0].role == Role.SYSTEM:
                messages = messages[1:]
            prompt = await self._prompt.render()
            if prompt:
                messages = (SystemMessage(prompt), *messages)
            tools = tuple(self._context.tools.values())
            await link.open(ModelRequest(messages, tools))
        await link.send_audio(chunk)

    def audio(self) -> AsyncIterator[bytes]:
        """Subscribe to output before sending input. One player owns the stream."""
        return self._channel().audio()

    async def interrupt(self, *, played_ms: int | None = None) -> None:
        """Interrupt playback independently of any running tool or approval."""
        await self._channel().interrupt(played_ms=played_ms)

    async def heard(self, message: UserMessage) -> None:
        """Admit each spoken input as a distinct turn, even during another reply."""
        await self._turns.submit(message)

    async def speech_started(self) -> None:
        await self._context.emit(SpeechStartedEvent())

    async def cancelled(self, call_ids: tuple[str, ...]) -> None:
        """A withdrawal aborts only the turn that still owes one of these results."""
        active = self._active
        if active is not None and not self._pending.isdisjoint(call_ids):
            await active.cancel()

    def _channel(self) -> RealtimeConnection:
        if self._link is None:
            raise SessionStateError("Use session.plugin(RealtimeLoop) on an open session")
        return self._link

    async def _respond(self, request: ModelRequest) -> ModelResponse:
        reply = await self._channel().respond(request)
        calls = reply.message.tool_calls
        visible = {tool.name for tool in request.tools}
        if any(call.name not in visible for call in calls):
            raise ProviderError("Realtime model requested a tool outside the admitted catalog")
        self._pending = {call.id for call in calls}
        return reply
