from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import replace
from types import TracebackType
from typing import TYPE_CHECKING, Self

from harnessed.errors import ConfigError, ProviderError
from harnessed.models.messages import Role
from harnessed.models.model import (
    GenerationSettings,
    ModelInfo,
    ModelRequest,
    ModelResponse,
    ModelStream,
)
from harnessed.models.pydantic_ai.conversion import history, provider_error, request_parameters
from harnessed.models.pydantic_ai.decisions import opening_instructions

from .conversation import Conversation, Signature
from .listener import Notice, RealtimeListener, SpeechStarted

if TYPE_CHECKING:
    from pydantic_ai.realtime import RealtimeModel as NativeRealtimeModel
    from pydantic_ai.realtime import RealtimeModelSettings
    from pydantic_ai.realtime.codec import RealtimeConnection

logger = logging.getLogger(__name__)


class RealtimeLink:
    """A session's live link to a realtime model, serving as the session's model.

    Each step delivers the messages the provider's conversation lacks and
    streams the response that answers them. The link connects on the first step
    or ``open()``, seeded with the conversation so far. It reconnects when the
    instructions or tools change, or when history loses messages the provider
    holds, as compaction does. Audio and notices flow outside the steps.

    ``request()`` is refused: a one-off request, such as a compaction summary,
    would speak into the live conversation. Give those a text model.
    """

    def __init__(
        self,
        model: NativeRealtimeModel,
        *,
        info: ModelInfo,
        settings: RealtimeModelSettings | None,
    ) -> None:
        self._native = model
        self._info = info
        self._native_settings = settings
        self._connecting = asyncio.Lock()
        self._stack: AsyncExitStack | None = None
        self._conversation: Conversation | None = None
        self._notices: asyncio.Queue[Notice] = asyncio.Queue()
        self._listener: RealtimeListener | None = None
        self._notifier: asyncio.Task[None] | None = None
        self._speech: asyncio.Queue[bytes | None] | None = None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    @property
    def info(self) -> ModelInfo:
        return self._info

    @property
    def settings(self) -> GenerationSettings:
        return _NO_SETTINGS

    @property
    def connected(self) -> bool:
        return self._conversation is not None and self._conversation.alive

    @property
    def input_sample_rate(self) -> int:
        """Sample rate, in Hz, of the mono PCM16 audio ``send_audio()`` takes."""
        return self._native.audio_input_sample_rate

    @property
    def output_sample_rate(self) -> int:
        """Sample rate, in Hz, of the mono PCM16 audio ``audio()`` yields."""
        return self._native.audio_output_sample_rate

    async def request(
        self,
        request: ModelRequest,  # noqa: ARG002 -- part of the Model protocol; every request is refused
    ) -> ModelResponse:
        raise ConfigError(
            f"Realtime model {self._info.name!r} answers only its session's steps; "
            "give one-off requests, such as compaction summaries, a text model"
        )

    @asynccontextmanager
    async def stream(self, request: ModelRequest) -> AsyncGenerator[ModelStream]:
        if request.output_schema is not None:
            raise ConfigError("Realtime sessions answer in speech; run the turn without an output")
        conversation = await self._conversation_for(request)
        response = await conversation.respond(request)
        try:
            yield response
        finally:
            if not response.ended:
                await self._stop_answering(conversation)

    async def open(self, seed: ModelRequest) -> None:
        """Connect, seeded with ``seed``, unless the link is connected already."""
        async with self._connecting:
            if not self.connected:
                await self._connect(seed)

    async def send_audio(self, chunk: bytes) -> None:
        """Send mono PCM16 audio at ``input_sample_rate`` to the connected provider."""
        conversation = self._conversation
        if conversation is None or not conversation.alive:
            raise ProviderError("The realtime link is not connected")
        await conversation.send_audio(chunk)

    async def interrupt(self, *, played_ms: int | None = None) -> None:
        """Stop the reply, dropping its unread audio; ``played_ms`` truncates what it said."""
        profile = self._native.profile
        if not profile.get("supports_interruption", False):
            raise ConfigError(f"Realtime model {self._info.name!r} cannot be interrupted")
        if played_ms is not None and not profile.get("supports_output_truncation", False):
            raise ConfigError("This realtime model cannot truncate its reply; omit played_ms")
        self._drop_unread_speech()
        conversation = self._conversation
        if conversation is not None and conversation.alive:
            await conversation.interrupt(played_ms=played_ms)

    def audio(self) -> AsyncIterator[bytes]:
        """Yield the model's speech as mono PCM16 at ``output_sample_rate``.

        Speech is kept from the first call on, across reconnects, until the
        link closes. A link has one reader.
        """
        if self._speech is None:
            self._speech = asyncio.Queue()
        return _drain(self._speech)

    def listen(self, listener: RealtimeListener) -> None:
        """Send notices to ``listener``, including those that arrived before."""
        self._listener = listener
        if self._notifier is None:
            self._notifier = asyncio.create_task(self._deliver(), name="harnessed:realtime-notices")

    async def aclose(self) -> None:
        notifier = self._notifier
        self._notifier = None
        if notifier is not None:
            notifier.cancel()
            await asyncio.gather(notifier, return_exceptions=True)
        await self._disconnect()
        if self._speech is not None:
            self._speech.put_nowait(None)

    async def _conversation_for(self, request: ModelRequest) -> Conversation:
        async with self._connecting:
            current = self._conversation
            if current is not None and current.serves(request):
                return current
            # A new provider session holds the history; the step delivers its new input.
            return await self._connect(_without_new_input(request))

    async def _connect(self, seed: ModelRequest) -> Conversation:
        await self._disconnect()
        stack = AsyncExitStack()
        try:
            connection = await stack.enter_async_context(self._connection(seed))
            conversation = Conversation(
                connection,
                Signature.of(seed),
                notify=self._notices.put_nowait,
                play=self._play,
            )
            stack.push_async_callback(conversation.aclose)
            conversation.start(seed)
        except BaseException as error:
            await stack.aclose()
            failure = provider_error(error) if isinstance(error, Exception) else None
            if failure is not None:
                raise failure from error
            raise
        self._stack = stack
        self._conversation = conversation
        return conversation

    def _connection(self, seed: ModelRequest) -> AbstractAsyncContextManager[RealtimeConnection]:
        from pydantic_ai import InstructionPart

        parameters = request_parameters(seed)
        # An empty list tells PydanticAI that the session has no instructions.
        parameters.instruction_parts = [
            InstructionPart(message.text) for message in opening_instructions(seed)
        ]
        return self._native.connect(
            messages=history(seed, self._info, responses_api=False, instructions_apart=True),
            model_settings=self._native_settings,
            model_request_parameters=parameters,
        )

    async def _disconnect(self) -> None:
        stack = self._stack
        self._stack = None
        self._conversation = None
        if stack is None:
            return
        try:
            await stack.aclose()
        except Exception:
            # A connection that fails to close is gone either way; the link reconnects.
            logger.warning("Closing the realtime connection failed", exc_info=True)

    async def _stop_answering(self, conversation: Conversation) -> None:
        try:
            await conversation.cancel()
        except ProviderError:
            logger.debug("Cancelling an unread realtime response failed", exc_info=True)

    def _play(self, chunk: bytes) -> None:
        if self._speech is not None:
            self._speech.put_nowait(chunk)

    def _drop_unread_speech(self) -> None:
        speech = self._speech
        while speech is not None and not speech.empty():
            speech.get_nowait()

    async def _deliver(self) -> None:
        while True:
            notice = await self._notices.get()
            listener = self._listener
            if listener is None:
                continue
            try:
                if isinstance(notice, SpeechStarted):
                    await listener.speech_started()
                else:
                    await listener.heard(notice)
            except Exception:
                # A failing listener loses this notice, not the conversation.
                logger.exception("Realtime listener failed")


async def _drain(speech: asyncio.Queue[bytes | None]) -> AsyncIterator[bytes]:
    while (chunk := await speech.get()) is not None:
        yield chunk
    # Leave the end marker for a reader that asks again.
    speech.put_nowait(None)


def _without_new_input(request: ModelRequest) -> ModelRequest:
    """The request's history without the trailing user messages its step delivers."""
    messages = request.messages
    end = len(messages)
    while end and messages[end - 1].role == Role.USER:
        end -= 1
    return replace(request, messages=messages[:end])


_NO_SETTINGS = GenerationSettings()
