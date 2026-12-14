from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import ClassVar, Literal, override

from harnessed.errors import ConfigError, ProviderError, SessionStateError
from harnessed.events import Message, StepOutcome, TransientEvent
from harnessed.hooks import ResolveDelegation
from harnessed.kernel import Inject, PluginScope, PluginState, hook, needs
from harnessed.models import (
    ModelRequest,
    ModelResponse,
    RealtimeConnection,
    RealtimeModel,
    Role,
    SystemMessage,
    ToolCall,
    ToolRequirementMode,
    ToolResult,
    UserMessage,
)
from harnessed.models.pydantic_ai import PydanticAIRealtime
from harnessed.prompts import SystemPromptStore
from harnessed.runtime.delegation import Delegation
from harnessed.runtime.loop import ActiveTurn, Loop
from harnessed.runtime.options import StepSettings
from harnessed.runtime.session import Turns
from harnessed.sessions import SessionContext
from harnessed.tools import ToolContext, tool

from .delegation import (
    BACKEND,
    PLAYBACK,
    TARGET,
    BackendConfig,
    DelegationMode,
    Mode,
    Target,
    playback,
)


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

    Set both ``delegate_to`` and ``mode`` to run a backend model or agent on
    every request (``"always"``) or when the voice calls ``ask_backend``
    (``"on_demand"``). Put backend tools and instructions on the delegated agent.

    Read the activated loop with ``session.plugin(RealtimeLoop)`` for microphone
    input and playback. The connection keeps listening during tool approvals.
    """

    requires_model: ClassVar[bool] = False
    emits = (SpeechStartedEvent,)
    _prompt = needs(SystemPromptStore)
    _context = needs(SessionContext)
    _turns = needs(Turns)
    _backend = PluginState[Delegation | None](lambda: None)
    _link = PluginState[RealtimeConnection | None](lambda: None)
    _active = PluginState[ActiveTurn | None](lambda: None)
    _pending = PluginState[set[str]](set)
    _spoken = PluginState[set[str]](set)
    _responded = PluginState[bool](lambda: False)

    def __init__(
        self,
        model: str | RealtimeModel,
        *,
        delegate_to: Target | None = None,
        mode: Mode | None = None,
        settings: StepSettings | None = None,
    ) -> None:
        super().__init__()
        self.delegation = BackendConfig.configure(delegate_to, mode)
        self._always = self.delegation is not None and self.delegation.mode is DelegationMode.ALWAYS
        self.model = PydanticAIRealtime(model) if isinstance(model, str) else model
        self._settings = settings if settings is not None else StepSettings()

    def __repr__(self) -> str:
        name = self.model.info.name
        if self.delegation is None:
            return f"RealtimeLoop({name!r})"
        return (
            f"RealtimeLoop({name!r}, delegate_to={self.delegation.name!r}, "
            f"mode='{self.delegation.mode}')"
        )

    @property
    def play_unsolicited_audio(self) -> bool:
        """Only a reply to reviewed backend text can speak in always mode."""
        return not self._always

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
        if self.delegation is not None:
            self._backend = Delegation(scope, self.delegation.target, name=TARGET)
        self._link = await scope.enter(self.model.connect(self))

    @override
    def instructions(self) -> str:
        if self.delegation is not None and self.delegation.mode is DelegationMode.ON_DEMAND:
            return (
                "Handle simple conversation directly. Use ask_backend for tasks that need "
                "reasoning or specialist tools. Include the relevant context in the task."
            )
        return ""

    @override
    async def run_turn(self, turn: ActiveTurn) -> None:
        start = await turn.start()
        if start.output_schema is not None:
            raise ConfigError("Realtime turns require speech output. Omit the output type.")
        await self._resume(turn)
        self._active = turn
        try:
            while not turn.ended:
                if self._always and not self._pending:
                    result = await turn.delegate(
                        TARGET, "Answer the latest user request in this conversation.", fork=True
                    )
                    if result is None:
                        await self._channel().reset()
                        break
                    self._pending = self._pending_action(turn)
                    if not self._pending:
                        raise ProviderError("Realtime delegation resolved to an unexpected tool")
                    continue
                self._responded = False
                step = await turn.exchange(self.model.info, self._respond)
                if step is None:
                    if not self._responded and not self._pending:
                        await self._channel().reset()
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
            seed = await self._seed()
            await link.open(seed)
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

    def _delegates(self) -> bool:
        return self.delegation is not None

    @hook(ResolveDelegation)
    def resolve(self, event: ResolveDelegation) -> ToolCall | None:
        if not self._always or event.target != TARGET:
            return None
        return ToolCall(BACKEND, {"task": event.task})

    @tool(name=BACKEND, when=_delegates, timeout_seconds=3600.0)
    async def ask_backend(self, task: str, *, context: Inject[ToolContext]) -> ToolResult:
        """Ask the backend agent to handle a task and return its answer."""
        if self._backend is None:
            raise ConfigError("Realtime delegation has no backend")
        return await self._backend.run(task, context=context, fork=self._always)

    async def _seed(self) -> ModelRequest:
        if self._always:
            return ModelRequest((PLAYBACK,))
        messages = self._context.messages
        if messages and messages[0].role == Role.SYSTEM:
            messages = messages[1:]
        prompt = await self._prompt.render()
        if prompt:
            messages = (SystemMessage(prompt), *messages)
        tools = tuple(self._context.tools.values())
        return ModelRequest(messages, tools)

    def _channel(self) -> RealtimeConnection:
        if self._link is None:
            raise SessionStateError("Use session.plugin(RealtimeLoop) on an open session")
        return self._link

    async def _resume(self, turn: ActiveTurn) -> None:
        if turn.ended:
            return
        steps = turn.steps
        if not steps:
            return
        if self._always:
            self._pending = self._pending_action(turn)
        # A pause can land between a committed answer and the turn's end record.
        last = steps[-1]
        answered = last.reason == StepOutcome.COMPLETED and any(
            isinstance(event, Message.AssistantEvent) and not event.message.tool_calls
            for event in last.events
        )
        if answered and await turn.may_stop():
            await turn.end()

    @staticmethod
    def _pending_action(turn: ActiveTurn) -> set[str]:
        # A failed playback attempt may follow a completed action on recovery.
        for step in reversed(turn.steps):
            action = step.action
            if action is not None:
                return {action.id} if action.name == BACKEND else set()
            if any(isinstance(event, Message.AssistantEvent) for event in step.events):
                break
        return set()

    async def _respond(self, request: ModelRequest) -> ModelResponse:
        if self._always:
            request = playback(request, self._pending, self._spoken)
        requirement = request.tool_requirement
        if requirement.mode is ToolRequirementMode.NONE:
            request = replace(request, tools=())
        elif requirement.name is not None:
            tools = tuple(tool for tool in request.tools if tool.name == requirement.name)
            request = replace(request, tools=tools)
        reply = await self._channel().respond(request)
        self._responded = True
        calls = reply.message.tool_calls
        if not calls and requirement.mode in (ToolRequirementMode.ANY, ToolRequirementMode.TOOL):
            raise ProviderError("Realtime model omitted a required tool call")
        visible = {tool.name for tool in request.tools}
        if any(call.name not in visible for call in calls):
            raise ProviderError("Realtime model requested a tool outside the admitted catalog")
        if self._always:
            self._spoken = {
                message.id for message in request.messages if isinstance(message, UserMessage)
            }
        self._pending = {call.id for call in calls}
        return reply
