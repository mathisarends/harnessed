from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any, NamedTuple, Self

from harnessed.errors import ProviderError
from harnessed.models import Message, ModelRequest, ModelResponse, ModelUsage, Role, ToolDefinition
from harnessed.models.pydantic_ai.conversion import (
    model_usage,
    opening_instructions,
    provider_error,
    tool_call,
)

from .delivery import Delivery, plan_delivery
from .listener import Notice, SpeechStarted, Withdrawn
from .responses import Reply
from .turns import SpokenTurns

if TYPE_CHECKING:
    from pydantic_ai.messages import RealtimeSessionErrorEvent
    from pydantic_ai.realtime.codec import (
        AudioDelta,
        InputTranscript,
        OutputTranscript,
        RealtimeConnection,
        RealtimeInput,
        SessionUsage,
        ToolCallCancelled,
    )
    from pydantic_ai.realtime.codec import ToolCall as NativeToolCall
    from pydantic_ai.realtime.lifecycle import (
        AnswersRevised,
        InputLost,
        ResponseEnded,
        ResponseRequestRefused,
        ResponseStarted,
        ToolCallsAbandoned,
        UserTurnClosed,
        UserTurnEnded,
        UserTurnStarted,
    )

logger = logging.getLogger(__name__)


class Signature(NamedTuple):
    """What a provider session is configured with when it opens."""

    instructions: tuple[str, ...]
    tools: tuple[ToolDefinition, ...]

    @classmethod
    def of(cls, request: ModelRequest) -> Self:
        instructions = tuple(message.text for message in opening_instructions(request))
        return cls(instructions, tuple(sorted(request.tools, key=_tool_name)))


class _Wait(NamedTuple):
    inputs: frozenset[int]
    turn: str | None
    reply: asyncio.Future[Reply | ProviderError]


class Conversation:
    """One provider connection and the conversation it holds.

    A reader task applies what the provider sends while steps deliver the
    messages it lacks. A step waits for the response that answers it: the one
    its sends asked for, or the one the provider started on its own for the
    spoken turn the step records. Inputs are counted, because the provider names
    them by their position among every send on the connection.
    """

    def __init__(
        self,
        connection: RealtimeConnection,
        signature: Signature,
        *,
        inferred_boundary: bool,
        play_unsolicited: bool,
        notify: Callable[[Notice], None],
        play: Callable[[bytes], None],
    ) -> None:
        self.signature = signature
        self._connection = connection
        self._notify = notify
        self._inferred_boundary = inferred_boundary
        self._play = play
        self._play_unsolicited = play_unsolicited
        self._early: deque[tuple[str, bytes]] = deque(maxlen=_EARLY_AUDIO_CHUNKS)
        self._sending = asyncio.Lock()
        self._sent = 0
        self._synced: set[str] = set()
        self._kept: set[str] = set()
        self._turns = SpokenTurns()
        self._next_usage: list[ModelUsage] = []
        self._unclaimed: Reply | None = None
        self._pending: dict[str, Reply] = {}
        self._speaking = False
        self._open: dict[str, Reply] = {}
        self._current: Reply | None = None
        self._waits: list[_Wait] = []
        self._replies: dict[str, asyncio.Future[Reply | ProviderError]] = {}
        self._gone: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._failure: ProviderError | None = None
        self._handlers = self._event_handlers()
        self._reader: asyncio.Task[None] | None = None

    @property
    def alive(self) -> bool:
        return self._failure is None

    def start(self, seed: ModelRequest) -> None:
        """Read the connection, which the provider seeded with ``seed``."""
        self._remember(seed.messages[len(opening_instructions(seed)) :])
        self._reader = asyncio.create_task(self._read(), name="harnessed:realtime-reader")

    def serves(self, request: ModelRequest) -> bool:
        """Whether this conversation can answer the request without a new session.

        System messages the request no longer carries stay in the provider's
        conversation; any other missing message means history was rewritten.
        """
        if not self.alive or Signature.of(request) != self.signature:
            return False
        present = {message.id for message in request.messages}
        return self._kept <= present

    async def respond(self, request: ModelRequest) -> ModelResponse:
        """Deliver what the conversation lacks and return the response answering it."""
        from pydantic_ai.realtime.codec import CreateResponse

        messages = request.messages[len(opening_instructions(request)) :]
        new = [message for message in messages if message.id not in self._synced]
        delivery = plan_delivery(new, spoken=self._turns.turn_of)
        async with self._sending:
            await self._send_all(delivery.context)
            wait = self._expect(delivery)
            try:
                await self._send_all(delivery.solicits)
                if not delivery.solicits and delivery.turn is None:
                    await self._send(CreateResponse())
            except BaseException:
                self._forget(wait)
                raise
        self._remember(messages)
        reply = await self._await(wait)
        self._admit_audio(reply)
        result = await reply.result()
        for call in result.message.tool_calls:
            self._pending.pop(call.id, None)
        return result

    async def send_audio(self, chunk: bytes) -> None:
        from pydantic_ai import BinaryAudio

        audio = BinaryAudio(chunk, media_type="audio/pcm")
        async with self._sending:
            await self._send(audio)

    async def interrupt(self, *, played_ms: int | None) -> None:
        """Cut the reply off where playback stopped, unless the provider already did."""
        from pydantic_ai.realtime.codec import CancelResponse, TruncateOutput

        self._early.clear()

        async with self._sending:
            if played_ms is not None:
                await self._send(TruncateOutput(audio_end_ms=played_ms))
            # A cancel racing the provider's own barge-in could cancel the next reply instead.
            if not (self._speaking and self._connection.interrupts_response_on_speech):
                await self._send(CancelResponse())

    async def aclose(self) -> None:
        reader = self._reader
        if reader is not None:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        self._close(ProviderError("The realtime connection closed"))

    def _remember(self, messages: Iterable[Message]) -> None:
        for message in messages:
            self._synced.add(message.id)
            if message.role != Role.SYSTEM:
                self._kept.add(message.id)

    def _expect(self, delivery: Delivery) -> _Wait:
        """Register the wait for the answer before the sends that cause it."""
        loop = asyncio.get_running_loop()
        if delivery.solicits:
            inputs = frozenset(range(self._sent, self._sent + len(delivery.solicits)))
            wait = _Wait(inputs, None, loop.create_future())
        elif delivery.turn is not None:
            reply = self._replies.setdefault(delivery.turn, loop.create_future())
            wait = _Wait(frozenset(), delivery.turn, reply)
        else:
            wait = _Wait(frozenset((self._sent,)), None, loop.create_future())
        if wait.inputs:
            self._waits.append(wait)
        return wait

    async def _await(self, wait: _Wait) -> Reply:
        try:
            async with asyncio.timeout(_RESPONSE_START_TIMEOUT_SECONDS):
                await asyncio.wait((wait.reply, self._gone), return_when=asyncio.FIRST_COMPLETED)
        except TimeoutError:
            raise ProviderError("The realtime provider started no response") from None
        finally:
            self._forget(wait)
        if not wait.reply.done():
            raise self._failure or ProviderError("The realtime connection closed")
        answer = wait.reply.result()
        if isinstance(answer, ProviderError):
            raise answer
        return answer

    def _forget(self, wait: _Wait) -> None:
        if wait in self._waits:
            self._waits.remove(wait)
        if wait.turn is not None:
            self._replies.pop(wait.turn, None)

    async def _send_all(self, contents: Iterable[RealtimeInput]) -> None:
        for content in contents:
            await self._send(content)

    async def _send(self, content: RealtimeInput) -> None:
        if self._failure is not None:
            raise self._failure
        # The provider counts every send, including one that fails.
        self._sent += 1
        try:
            settled = await self._connection.send(content)
        except Exception as error:
            failure = provider_error(error)
            if failure is None and not isinstance(error, self._connection.transport_errors):
                raise
            failure = failure or ProviderError(f"Realtime send failed: {type(error).__name__}")
            self._close(failure)
            raise failure from error
        for event in settled or ():
            self._apply(event)

    async def _read(self) -> None:
        try:
            async for frame in self._connection.frames():
                for event in frame:
                    self._apply(event)
                current = self._current
                if current is not None and current.flush_calls():
                    self._admit_speech(current)
                if self._failure is not None:
                    return
        except Exception as error:
            # Any failure ends the connection; the steps waiting on it see a provider error.
            failure = provider_error(error)
            if failure is None:
                logger.warning("Realtime connection failed", exc_info=error)
                failure = ProviderError(f"Realtime connection failed: {type(error).__name__}")
            self._close(failure)
            return
        self._close(ProviderError("The realtime connection closed"))

    def _close(self, failure: ProviderError) -> None:
        if self._failure is None:
            self._failure = failure
        for response in self._open.values():
            response.fail(failure)
        self._open.clear()
        self._current = None
        if not self._gone.done():
            self._gone.set_result(None)

    def _apply(self, event: object) -> None:
        handler = self._handlers.get(type(event))
        if handler is not None:
            handler(event)

    def _event_handlers(self) -> dict[type, Callable[[Any], None]]:
        """Map each event type the conversation follows to its handler."""
        from pydantic_ai.messages import (
            RealtimeInputSpeechEndEvent,
            RealtimeInputSpeechStartEvent,
            RealtimeSessionErrorEvent,
        )
        from pydantic_ai.realtime import codec, lifecycle

        # Handlers take the type they are registered for; frames mix many event types.
        return {
            codec.AudioDelta: self._audio,
            codec.OutputTranscript: self._output_transcript,
            codec.InputTranscript: self._input_transcript,
            codec.ToolCall: self._tool_call,
            codec.ToolCallCancelled: self._withdraw,
            lifecycle.ToolCallsAbandoned: self._withdraw,
            lifecycle.AnswersRevised: self._revised,
            lifecycle.UserTurnEnded: self._turn_joined,
            codec.SessionUsage: self._usage,
            RealtimeInputSpeechStartEvent: self._speech_started,
            RealtimeInputSpeechEndEvent: self._speech_ended,
            RealtimeSessionErrorEvent: self._provider_error,
            lifecycle.ResponseStarted: self._response_started,
            lifecycle.ResponseEnded: self._response_ended,
            lifecycle.UserTurnStarted: self._turn_started,
            lifecycle.UserTurnClosed: self._turn_closed,
            lifecycle.InputLost: self._unanswered,
            lifecycle.ResponseRequestRefused: self._unanswered,
        }

    def _response_of(self, response_id: str | None) -> Reply | None:
        if response_id is None:
            return self._current
        return self._open.get(response_id)

    def _response_started(self, event: ResponseStarted) -> None:
        response = Reply(event.response_id)
        for usage in self._next_usage:
            response.record_usage(usage)
        self._next_usage.clear()
        self._open[event.response_id] = response
        self._current = response
        if event.answers:
            self._answer(frozenset(event.answers), response)
            return
        if not self._play_unsolicited:
            return
        if event.user_turn_id is None:
            # Gemini may start and even finish speaking before naming the input.
            self._unclaimed = response
        else:
            self._bind(event.user_turn_id, response)

    def _turn_joined(self, event: UserTurnEnded) -> None:
        response = self._unclaimed
        if response is not None and event.before_response == response.response_id:
            self._unclaimed = None
            self._bind(event.turn_id, response)

    def _bind(self, turn: str, response: Reply) -> None:
        response.turn = turn
        reply = self._replies.setdefault(turn, asyncio.get_running_loop().create_future())
        if not reply.done():
            reply.set_result(response)

    def _revised(self, event: AnswersRevised) -> None:
        response = self._open.get(event.response_id)
        if response is not None and event.claimed:
            self._answer(frozenset(event.claimed), response)

    def _answer(self, answered: frozenset[int], response: Reply) -> None:
        wait = next((wait for wait in self._waits if wait.inputs & answered), None)
        if wait is None:
            logger.debug("Realtime response %s answers no step", response.response_id)
            return
        self._waits.remove(wait)
        self._admit_audio(response)
        if not wait.reply.done():
            wait.reply.set_result(response)

    def _response_ended(self, event: ResponseEnded) -> None:
        response = self._open.pop(event.response_id, None)
        if response is None:
            return
        if self._current is response:
            self._current = None
        if event.status in _FAILED:
            response.fail(ProviderError(f"Realtime response {event.status}"))
        else:
            response.end(event.finish_reason, cancelled=event.status == "cancelled")
            self._admit_speech(response)

    def _admit_speech(self, response: Reply) -> None:
        # Some providers close a partial transcript only after receiving tool results.
        if response.turn is not None and response.needs_results:
            message = self._turns.closed(response.turn)
            if message is not None:
                self._notify(message)

    def _unanswered(self, event: InputLost | ResponseRequestRefused) -> None:
        lost = frozenset(event.input_ids)
        for wait in [wait for wait in self._waits if wait.inputs & lost]:
            self._waits.remove(wait)
            if not wait.reply.done():
                wait.reply.set_result(ProviderError("The realtime provider will not answer"))

    def _audio(self, event: AudioDelta) -> None:
        response = self._response_of(event.response_id)
        if response is None:
            return
        if response.solicited:
            self._play(event.data)
        elif self._play_unsolicited:
            # Speech may arrive before admission of the corresponding transcript.
            self._early.append((response.response_id, event.data))

    def _admit_audio(self, reply: Reply) -> None:
        if reply.solicited:
            return
        reply.solicited = True
        for _ in range(len(self._early)):
            response_id, data = self._early.popleft()
            if response_id == reply.response_id:
                self._play(data)
            else:
                self._early.append((response_id, data))

    def _output_transcript(self, event: OutputTranscript) -> None:
        response = self._response_of(event.response_id)
        if response is not None:
            response.transcribe(event.text, item=event.item_id or "", final=event.is_final)

    def _tool_call(self, event: NativeToolCall) -> None:
        from pydantic_ai import ToolCallPart

        response = self._response_of(event.response_id)
        if response is None:
            logger.warning("Realtime tool call %s outside a response", event.tool_call_id)
            return
        part = ToolCallPart(event.tool_name, event.args, tool_call_id=event.tool_call_id)
        response.call(
            tool_call(part),
            continues=event.response_continues,
            usage_follows=self._inferred_boundary and event.response_usage_follows,
        )
        self._pending[event.tool_call_id] = response

    def _withdraw(self, event: ToolCallCancelled | ToolCallsAbandoned) -> None:
        ids = tuple(event.tool_call_ids)
        for call_id in ids:
            response = self._pending.pop(call_id, None)
            if response is not None:
                response.withdraw(ids)
        self._notify(Withdrawn(ids))

    def _usage(self, event: SessionUsage) -> None:
        if not event.response_scoped:
            return
        response = self._response_of(event.provider_response_id)
        if response is not None:
            response.record_usage(model_usage(event.usage))
        elif event.provider_response_id is None:
            # GPT Live reports the delegated answer's tokens before it starts speaking.
            self._next_usage.append(model_usage(event.usage))

    def _input_transcript(self, event: InputTranscript) -> None:
        message = self._turns.transcribed(
            event.text, item_id=event.item_id, final=event.is_final, cumulative=event.cumulative
        )
        if message is not None:
            self._notify(message)
        elif self._unclaimed is None and self._current is not None:
            self._admit_speech(self._current)

    def _turn_started(self, event: UserTurnStarted) -> None:
        self._turns.started(event.turn_id)

    def _turn_closed(self, event: UserTurnClosed) -> None:
        message = self._turns.closed(event.turn_id)
        if message is not None:
            self._notify(message)

    def _speech_started(self, _event: object) -> None:
        self._early.clear()
        self._speaking = True
        self._notify(SpeechStarted())

    def _speech_ended(self, _event: object) -> None:
        self._speaking = False

    def _provider_error(self, event: RealtimeSessionErrorEvent) -> None:
        if event.recoverable:
            logger.warning("Realtime provider reported an error: %s", event.message)
        else:
            self._close(ProviderError(event.message))


def _tool_name(tool: ToolDefinition) -> str:
    return tool.name


_EARLY_AUDIO_CHUNKS = 128
_RESPONSE_START_TIMEOUT_SECONDS = 30.0
_FAILED = frozenset(("failed", "lost"))
