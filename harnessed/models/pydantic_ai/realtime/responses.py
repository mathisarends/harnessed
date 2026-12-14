import asyncio

from harnessed.errors import ProviderError
from harnessed.models import AssistantMessage, ModelResponse, ModelUsage, StopReason, ToolCall
from harnessed.models.model import sum_usage
from harnessed.models.pydantic_ai.conversion import stop_reason


class Reply:
    """Collect one decision. A provider can keep speaking past the decision boundary."""

    def __init__(self, response_id: str) -> None:
        self.response_id = response_id
        self.turn: str | None = None
        self.solicited = False
        self._text: dict[str, str] = {}
        self._usage: list[ModelUsage] = []
        self._calls: list[ToolCall] = []
        self._ready = asyncio.Event()
        self._failure: ProviderError | None = None
        self._reason = StopReason.END
        self._continues = False
        self._awaiting_usage = False

    @property
    def needs_results(self) -> bool:
        return bool(self._calls) and self._ready.is_set()

    def transcribe(self, text: str, *, item: str, final: bool) -> None:
        current = self._text.get(item, "")
        snapshot = final and text and (item or text.startswith(current))
        self._text[item] = text if snapshot else current + text

    def call(self, call: ToolCall, *, continues: bool, usage_follows: bool) -> None:
        self._calls.append(call)
        self._continues = self._continues or continues
        self._awaiting_usage = self._awaiting_usage or usage_follows

    def record_usage(self, usage: ModelUsage) -> None:
        self._usage.append(usage)
        if self._awaiting_usage:
            self._continues = True

    def withdraw(self, ids: tuple[str, ...]) -> None:
        self._calls = [call for call in self._calls if call.id not in ids]
        if not self._calls:
            self._continues = False
            self._awaiting_usage = False
            if self._reason is StopReason.TOOL_CALLS:
                self._reason = StopReason.ABORTED

    def flush_calls(self) -> bool:
        """Release a whole frame together if waiting for its terminal would deadlock."""
        if self._ready.is_set() or not self._continues:
            return False
        self.end("tool_call")
        return True

    def end(self, finish_reason: str | None, *, cancelled: bool = False) -> None:
        if self._ready.is_set():
            return
        if cancelled:
            self._calls.clear()
            self._reason = StopReason.ABORTED
        else:
            self._reason = stop_reason(finish_reason, calls=bool(self._calls))
        self._ready.set()

    def fail(self, failure: ProviderError) -> None:
        self._failure = failure
        self._ready.set()

    async def result(self) -> ModelResponse:
        await self._ready.wait()
        if self._failure is not None:
            raise self._failure
        message = AssistantMessage("\n".join(self._text.values()), tuple(self._calls))
        return ModelResponse(message, sum_usage(self._usage), self._reason)
