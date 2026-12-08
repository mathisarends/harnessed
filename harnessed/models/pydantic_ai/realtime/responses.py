import asyncio
from typing import Self

from harnessed.errors import ProviderError
from harnessed.models.messages import AssistantMessage, ToolCall
from harnessed.models.model import ModelChunk, ModelResponse, ModelUsage, StopReason, sum_usage
from harnessed.models.pydantic_ai.conversion import stop_reason

from .transcripts import fold_transcript


class ResponseStream:
    """One provider response, streamed to the step that answers with it.

    The connection's reader fills it while the step reads its chunks, so a
    response the provider started before its step began is read from its start.
    Each output item's transcript becomes one line of the assistant message.
    """

    def __init__(self, response_id: str) -> None:
        self.response_id = response_id
        self._chunks: asyncio.Queue[ModelChunk | ProviderError | None] = asyncio.Queue()
        self._items: dict[str, str] = {}
        self._calls: list[ToolCall] = []
        self._usages: list[ModelUsage] = []
        self._stop = StopReason.END
        self._ended = False

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> ModelChunk:
        item = await self._chunks.get()
        if item is None:
            # Keep the end marker for a reader that iterates again.
            self._chunks.put_nowait(None)
            raise StopAsyncIteration
        if isinstance(item, ProviderError):
            raise item
        return item

    @property
    def ended(self) -> bool:
        """Whether the provider ended the response or its connection failed."""
        return self._ended

    @property
    def usage(self) -> ModelUsage | None:
        if not self._usages:
            return None
        return sum_usage(self._usages)

    def transcribe(self, text: str, *, item: str, final: bool) -> None:
        """Add transcript text of one output item, streaming what it appends."""
        if self._ended:
            return
        previous = self._items.get(item, "")
        update = fold_transcript(previous, text, final=final)
        if not update.appended:
            self._items[item] = update.text
            return
        # The message joins items with a newline, so the stream does as well.
        separator = "\n" if not previous and any(self._items.values()) else ""
        self._items[item] = update.text
        self._chunks.put_nowait(ModelChunk(text=separator + update.appended))

    def call(self, call: ToolCall) -> None:
        if self._ended:
            return
        self._calls.append(call)
        self._chunks.put_nowait(ModelChunk(tool_call=call))

    def record_usage(self, usage: ModelUsage) -> None:
        self._usages.append(usage)

    def end(self, finish_reason: str | None) -> None:
        """End the response with the provider's finish reason, if it gave one."""
        if self._ended:
            return
        self._ended = True
        self._stop = stop_reason(finish_reason, calls=bool(self._calls))
        self._chunks.put_nowait(None)

    def fail(self, error: ProviderError) -> None:
        if self._ended:
            return
        self._ended = True
        self._chunks.put_nowait(error)

    def response(self) -> ModelResponse:
        text = "\n".join(item for item in self._items.values() if item)
        message = AssistantMessage(text, tuple(self._calls))
        return ModelResponse(message, self.usage or ModelUsage(0), self._stop)
