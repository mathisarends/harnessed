import asyncio
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from typing import Any

from harnessed.errors import HarnessedError
from harnessed.models import (
    AssistantMessage,
    GenerationSettings,
    ModelChunk,
    ModelInfo,
    ModelRequest,
    ModelResponse,
    ModelUsage,
    StopReason,
    ToolCall,
    ToolRequirement,
    ToolRequirementMode,
)
from harnessed.models.assistant_text import AssistantTextBuffer
from harnessed.tools.references import ToolReference, call_arguments, tool_reference


class ScriptExhausted(HarnessedError, RuntimeError):
    """A ScriptedModel received more requests than it has scripted responses."""


class ScriptMismatch(HarnessedError, AssertionError):
    """A scripted response breaks the tool requirement of the request it answers."""


class ScriptedModel:
    """A structural Model with deterministic responses and recorded requests.

    Each response must meet its request's ``tool_requirement`` the way a
    provider would; otherwise the request fails with ``ScriptMismatch``.
    """

    def __init__(
        self,
        responses: Iterable[str | ModelResponse | Iterable[ModelChunk]],
        *,
        info: ModelInfo | None = None,
        settings: GenerationSettings | None = None,
    ) -> None:
        self.info = info if info is not None else ModelInfo("scripted", context_window=128_000)
        self.settings = settings if settings is not None else GenerationSettings()
        self.responses = deque(responses)
        self.requests: list[ModelRequest] = []

    @asynccontextmanager
    async def stream(self, request: ModelRequest):
        self.requests.append(request)
        if not self.responses:
            raise ScriptExhausted("ScriptedModel ran out of responses")
        response = self.responses.popleft()
        chunks = (ModelChunk(text=response),) if isinstance(response, str) else response
        stream = _Stream(chunks, requirement=request.tool_requirement)
        try:
            yield stream
        finally:
            await stream.aclose()

    async def request(self, request: ModelRequest) -> ModelResponse:
        async with self.stream(request) as stream:
            async for _ in stream:
                pass
            return stream.response()


class CallbackModel:
    """Build a test Model from a controlled asynchronous chunk generator."""

    def __init__(
        self,
        callback: Callable[[ModelRequest], AsyncIterator[ModelChunk]],
        *,
        info: ModelInfo | None = None,
        settings: GenerationSettings | None = None,
    ) -> None:
        self.callback = callback
        self.info = info if info is not None else ModelInfo("callback", context_window=128_000)
        self.settings = settings if settings is not None else GenerationSettings()
        self.requests: list[ModelRequest] = []

    @asynccontextmanager
    async def stream(self, request: ModelRequest):
        self.requests.append(request)
        stream = _Stream(self.callback(request))
        try:
            yield stream
        finally:
            await stream.aclose()

    async def request(self, request: ModelRequest) -> ModelResponse:
        async with self.stream(request) as stream:
            async for _ in stream:
                pass
            return stream.response()


def _response_chunks(response: ModelResponse) -> Iterable[ModelChunk]:
    message = response.message
    if isinstance(message.content, str):
        yield ModelChunk(text=message.content, reasoning=message.reasoning)
    else:
        if message.reasoning:
            yield ModelChunk(reasoning=message.reasoning)
        for item in message.content:
            yield ModelChunk(text=item.text, text_part=item.ref)
    for call in message.tool_calls:
        yield ModelChunk(tool_call=call)
    yield ModelChunk(usage=response.usage, stop_reason=response.stop_reason)


class _Stream:
    def __init__(
        self,
        chunks: ModelResponse | Iterable[ModelChunk] | AsyncIterator[ModelChunk],
        *,
        requirement: ToolRequirement | None = None,
    ) -> None:
        self._requirement = requirement
        self._provided = chunks if isinstance(chunks, ModelResponse) else None
        if isinstance(chunks, ModelResponse):
            chunks = _response_chunks(chunks)
        self._chunks = chunks if isinstance(chunks, AsyncIterator) else iter(chunks)
        self._text = AssistantTextBuffer()
        self._reasoning: list[str] = []
        self._calls = []
        self._usage: ModelUsage | None = None
        self._stop_reason = None
        self._response: ModelResponse | None = None
        self._closed = False

    def __aiter__(self):
        return self

    async def __anext__(self) -> ModelChunk:
        if self._closed or self._response is not None:
            raise StopAsyncIteration
        await asyncio.sleep(0)
        try:
            chunk = (
                await anext(self._chunks)
                if isinstance(self._chunks, AsyncIterator)
                else next(self._chunks)
            )
        except (StopIteration, StopAsyncIteration):
            self._response = self._provided or ModelResponse(
                AssistantMessage(
                    self._text.content(),
                    tuple(self._calls),
                    reasoning="".join(self._reasoning),
                ),
                self._usage or ModelUsage(0),
                self._stop_reason or (StopReason.TOOL_CALLS if self._calls else StopReason.END),
            )
            if self._requirement is not None:
                _check_requirement(self._requirement, self._response.message.tool_calls)
            raise StopAsyncIteration from None
        self._text.append(chunk.text, chunk.text_part)
        self._reasoning.append(chunk.reasoning)
        if chunk.tool_call is not None:
            self._calls.append(chunk.tool_call)
        if chunk.usage is not None:
            self._usage = chunk.usage
        if chunk.stop_reason is not None:
            self._stop_reason = chunk.stop_reason
        return chunk

    @property
    def usage(self) -> ModelUsage | None:
        return self._response.usage if self._response is not None else self._usage

    def response(self) -> ModelResponse:
        if self._response is None:
            raise RuntimeError("Finish the stream before reading its response")
        return self._response

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        if close_async := getattr(self._chunks, "aclose", None):
            await close_async()
        elif close := getattr(self._chunks, "close", None):
            close()


def _check_requirement(requirement: ToolRequirement, calls: tuple[ToolCall, ...]) -> None:
    names = [call.name for call in calls]
    match requirement.mode:
        case ToolRequirementMode.ANY if not names:
            problem = "requires a tool call, but the response calls none"
        case ToolRequirementMode.NONE if names:
            problem = f"rules out tool calls, but the response calls {names}"
        case ToolRequirementMode.TOOL if not names or any(n != requirement.name for n in names):
            problem = f"requires a call to {requirement.name!r}, but the response calls {names}"
        case _:
            return
    raise ScriptMismatch(f"The request {problem}")


def reply(text: str, *, reasoning: str = "", usage: ModelUsage | None = None) -> ModelResponse:
    """Script a completed assistant response."""
    return ModelResponse(
        AssistantMessage(text, reasoning=reasoning),
        usage if usage is not None else ModelUsage(0),
    )


def call(  # smelt: ignore[typing/implicit-keyword-contract] -- The scripted tool names them.
    name: str | Callable[..., Any] | ToolReference, /, **arguments
) -> ModelResponse:
    """Script one model tool call; keyword arguments are its model-supplied form.

    A ``@tool`` method validates the arguments against its parameters. A plain
    name scripts the wire call as a model would send it, including unknown names.
    """
    if not isinstance(name, str):
        reference = tool_reference(name)
        arguments = call_arguments(reference, arguments)
        name = reference.name
    return ModelResponse(
        AssistantMessage(tool_calls=(ToolCall(name, arguments),)),
        stop_reason=StopReason.TOOL_CALLS,
    )
