from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any, NamedTuple, Self

from harnessed.errors import ProviderError
from harnessed.models.messages import Message, Role
from harnessed.models.model import ModelRequest, ToolDefinition
from harnessed.models.pydantic_ai.conversion import model_usage, provider_error, tool_call
from harnessed.models.pydantic_ai.decisions import opening_instructions

from .delivery import Delivery, plan_delivery
from .listener import Notice, SpeechStarted
from .responses import ResponseStream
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
    )
    from pydantic_ai.realtime.codec import ToolCall as NativeToolCall
    from pydantic_ai.realtime.lifecycle import (
        InputLost,
        ResponseEnded,
        ResponseRequestRefused,
        ResponseStarted,
        UserTurnClosed,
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
    reply: asyncio.Future[ResponseStream | ProviderError]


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
        notify: Callable[[Notice], None],
        play: Callable[[bytes], None],
    ) -> None:
        self.signature = signature
        self._connection = connection
        self._notify = notify
        self._play = play
        self._sending = asyncio.Lock()
        self._sent = 0
        self._synced: set[str] = set()
        self._kept: set[str] = set()
        self._turns = SpokenTurns()
        self._last_turn: str | None = None
        self._speaking = False
        self._open: dict[str, ResponseStream] = {}
        self._current: ResponseStream | None = None
        self._waits: list[_Wait] = []
        self._replies: dict[str, asyncio.Future[ResponseStream | ProviderError]] = {}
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

    async def respond(self, request: ModelRequest) -> ResponseStream:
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
        return await self._await(wait)

    async def send_audio(self, chunk: bytes) -> None:
        from pydantic_ai import BinaryAudio

        audio = BinaryAudio(chunk, media_type="audio/pcm")
        async with self._sending:
            await self._send(audio)

    async def interrupt(self, *, played_ms: int | None) -> None:
        """Cut the reply off where playback stopped, unless the provider already did."""
        from pydantic_ai.realtime.codec import CancelResponse, TruncateOutput

        async with self._sending:
            if played_ms is not None:
                await self._send(TruncateOutput(audio_end_ms=played_ms))
            # A cancel racing the provider's own barge-in could cancel the next reply instead.
            if not (self._speaking and self._connection.interrupts_response_on_speech):
                await self._send(CancelResponse())

    async def cancel(self) -> None:
        """Stop the response under way, for a step that stopped reading it."""
        from pydantic_ai.realtime.codec import CancelResponse

        if not self.alive:
            return
        async with self._sending:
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

    async def _await(self, wait: _Wait) -> ResponseStream:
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

    def _response_of(self, response_id: str | None) -> ResponseStream | None:
        if response_id is None:
            return self._current
        return self._open.get(response_id)

    def _response_started(self, event: ResponseStarted) -> None:
        response = ResponseStream(event.response_id)
        self._open[event.response_id] = response
        self._current = response
        if event.answers:
            self._answer(frozenset(event.answers), response)
            return
        # The provider answers a spoken turn on its own.
        turn = event.user_turn_id or self._last_turn
        if turn is None:
            logger.debug("Realtime response %s answers no input", event.response_id)
            return
        reply = self._replies.setdefault(turn, asyncio.get_running_loop().create_future())
        if reply.done():
            logger.debug("Realtime response %s repeats a reply", event.response_id)
            return
        reply.set_result(response)

    def _answer(self, answered: frozenset[int], response: ResponseStream) -> None:
        wait = next((wait for wait in self._waits if wait.inputs & answered), None)
        if wait is None:
            logger.debug("Realtime response %s answers no step", response.response_id)
            return
        self._waits.remove(wait)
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
            response.end(event.finish_reason)

    def _unanswered(self, event: InputLost | ResponseRequestRefused) -> None:
        lost = frozenset(event.input_ids)
        for wait in [wait for wait in self._waits if wait.inputs & lost]:
            self._waits.remove(wait)
            if not wait.reply.done():
                wait.reply.set_result(ProviderError("The realtime provider will not answer"))

    def _audio(self, event: AudioDelta) -> None:
        self._play(event.data)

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
        response.call(tool_call(part))

    def _usage(self, event: SessionUsage) -> None:
        response = self._response_of(event.provider_response_id)
        if event.response_scoped and response is not None:
            response.record_usage(model_usage(event.usage))

    def _input_transcript(self, event: InputTranscript) -> None:
        message = self._turns.transcribed(
            event.text, item_id=event.item_id, final=event.is_final, cumulative=event.cumulative
        )
        if message is not None:
            self._notify(message)

    def _turn_started(self, event: UserTurnStarted) -> None:
        self._turns.started(event.turn_id)
        self._last_turn = event.turn_id

    def _turn_closed(self, event: UserTurnClosed) -> None:
        message = self._turns.closed(event.turn_id)
        if message is not None:
            self._notify(message)

    def _speech_started(self, _event: object) -> None:
        self._speaking = True
        self._notify(SpeechStarted())

    def _speech_ended(self, _event: object) -> None:
        self._speaking = False

    def _provider_error(self, event: RealtimeSessionErrorEvent) -> None:
        logger.warning("Realtime provider reported an error: %s", event.message)


def _tool_name(tool: ToolDefinition) -> str:
    return tool.name


_RESPONSE_START_TIMEOUT_SECONDS = 30.0
_FAILED = frozenset(("failed", "lost"))
