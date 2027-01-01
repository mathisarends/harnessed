from collections.abc import AsyncIterator, Iterable
from contextlib import AbstractAsyncContextManager
from dataclasses import field, replace
from enum import StrEnum
from typing import Annotated, Protocol, Self, runtime_checkable

from pydantic import Field
from pydantic.dataclasses import dataclass

from harnessed.errors import ConfigError, RecordError

from .diagnostics import ModelDiagnostic
from .messages import AssistantMessage, Message, TextPartRef, ToolCall, ToolMessage
from .values import VALUE_CONFIG, JSONMapping, NonEmptyText


@dataclass(frozen=True, slots=True, kw_only=True, config=VALUE_CONFIG)
class GenerationSettings:
    __hash__ = None
    max_tokens: Annotated[int, Field(ge=1)] | None = None
    temperature: Annotated[float, Field(ge=0)] | None = None
    provider_options: JSONMapping = field(default_factory=dict)

    def __post_init__(self) -> None:
        if {"max_tokens", "temperature"} & self.provider_options.keys():
            raise ConfigError("Use the typed generation fields for max_tokens and temperature")

    def override(self, settings: Self | None) -> Self:
        if settings is None:
            return self
        return replace(
            self,
            max_tokens=self.max_tokens if settings.max_tokens is None else settings.max_tokens,
            temperature=self.temperature if settings.temperature is None else settings.temperature,
            provider_options={**self.provider_options, **settings.provider_options},
        )


class StopReason(StrEnum):
    END = "end"
    TOOL_CALLS = "tool_calls"
    MAX_TOKENS = "max_tokens"
    CONTENT_FILTER = "content_filter"
    ERROR = "error"


class OutputMode(StrEnum):
    AUTO = "auto"
    NATIVE = "native"
    TOOL = "tool"


class TokenLimitBehavior(StrEnum):
    ACCEPT = "accept"
    CONTINUE = "continue"
    FAIL = "fail"


class UsagePurpose(StrEnum):
    RESPONSE = "response"
    COMPACTION = "compaction"
    DECISION = "decision"


class ToolKind(StrEnum):
    FUNCTION = "function"
    TOOL_SEARCH = "tool_search"
    DISPATCH = "dispatch"


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ToolDefinition:
    __hash__ = None
    name: NonEmptyText
    description: str
    parameters: JSONMapping
    deferred: bool = field(default=False, kw_only=True)
    kind: ToolKind = field(default=ToolKind.FUNCTION, kw_only=True)


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class OutputSchema:
    __hash__ = None
    id: NonEmptyText
    name: NonEmptyText
    json_schema: JSONMapping
    wrapped: bool = False
    mode: OutputMode = OutputMode.AUTO


class ToolRequirementMode(StrEnum):
    AUTO = "auto"
    ANY = "any"
    NONE = "none"
    TOOL = "tool"


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ToolRequirement:
    mode: ToolRequirementMode = ToolRequirementMode.AUTO
    name: NonEmptyText | None = None

    def __post_init__(self) -> None:
        if (self.mode is ToolRequirementMode.TOOL) != (self.name is not None):
            raise ConfigError("A tool requirement names a tool exactly when its mode is TOOL")

    @classmethod
    def auto(cls) -> Self:
        return cls()

    @classmethod
    def any_tool(cls) -> Self:
        return cls(ToolRequirementMode.ANY)

    @classmethod
    def no_tool(cls) -> Self:
        return cls(ToolRequirementMode.NONE)

    @classmethod
    def tool(cls, name: str) -> Self:
        return cls(ToolRequirementMode.TOOL, name)


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ModelRequest:
    __hash__ = None
    messages: tuple[Message, ...]
    tools: tuple[ToolDefinition, ...] = ()
    settings: GenerationSettings = field(default_factory=GenerationSettings)
    output_schema: OutputSchema | None = None
    tool_requirement: ToolRequirement = field(default_factory=ToolRequirement, kw_only=True)
    stable_messages: Annotated[int, Field(ge=0)] | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        _check_requirement(self.tool_requirement, self.tools)

    @property
    def tool_search(self) -> ToolDefinition | None:
        if not any(tool.deferred for tool in self.tools):
            return None
        return next((tool for tool in self.tools if tool.kind is ToolKind.TOOL_SEARCH), None)

    @property
    def revealed_tools(self) -> tuple[str, ...]:
        search = self.tool_search
        if search is None:
            return ()
        searches: set[str] = set()
        for message in self.messages:
            searches.update(call.id for call in message.tool_calls if call.name == search.name)
        deferred = {tool.name for tool in self.tools if tool.deferred}
        revealed: dict[str, None] = {}
        for message in self.messages:
            if (
                isinstance(message, ToolMessage)
                and message.tool_call_id in searches
                and not message.is_error
            ):
                revealed.update(dict.fromkeys(n for n in message.revealed_tools if n in deferred))
        return tuple(revealed)

    def append_message(self, message: Message) -> Self:
        return replace(self, messages=(*self.messages, message))


def _check_requirement(requirement: ToolRequirement, tools: tuple[ToolDefinition, ...]) -> None:
    if requirement.mode is ToolRequirementMode.ANY and not tools:
        raise RecordError("A request that requires a tool call needs tools")
    if requirement.mode is ToolRequirementMode.TOOL and all(
        tool.name != requirement.name for tool in tools
    ):
        raise RecordError(
            f"The required tool {requirement.name!r} is not among the request's tools"
        )


def resolve_request_settings(request: ModelRequest, defaults: GenerationSettings) -> ModelRequest:
    return replace(request, settings=defaults.override(request.settings))


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ModelUsage:
    input_tokens: Annotated[int, Field(ge=0)]
    output_tokens: Annotated[int, Field(ge=0)] = 0
    cache_read_tokens: Annotated[int, Field(ge=0)] | None = None
    cache_write_tokens: Annotated[int, Field(ge=0)] | None = None
    reasoning_tokens: Annotated[int, Field(ge=0)] | None = None
    cost: Annotated[float, Field(ge=0)] | None = None
    cache_write_1h_tokens: Annotated[int, Field(ge=0)] | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        if self.cache_write_1h_tokens is not None and (
            self.cache_write_tokens is None or self.cache_write_1h_tokens > self.cache_write_tokens
        ):
            raise RecordError("cache_write_1h_tokens must be part of cache_write_tokens")

    @property
    def cache_hit_rate(self) -> float | None:
        if self.cache_read_tokens is None or self.input_tokens == 0:
            return None
        return self.cache_read_tokens / self.input_tokens

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def sum_usage(usages: Iterable[ModelUsage]) -> ModelUsage:
    values = tuple(usages)
    input_tokens = sum(value.input_tokens for value in values)
    output_tokens = sum(value.output_tokens for value in values)
    return ModelUsage(
        input_tokens,
        output_tokens,
        _sum_if_all_known(value.cache_read_tokens for value in values),
        _sum_if_all_known(value.cache_write_tokens for value in values),
        _sum_if_all_known(value.reasoning_tokens for value in values),
        _sum_if_all_known(value.cost for value in values),
        cache_write_1h_tokens=_sum_if_all_known(value.cache_write_1h_tokens for value in values),
    )


def _sum_if_all_known[N: (int, float)](counts: Iterable[N | None]) -> N | None:
    values = iter(counts)
    total = next(values, None)
    if total is None:
        return None
    for value in values:
        if value is None:
            return None
        total += value
    return total


class ToolArgumentsMode(StrEnum):
    APPEND = "append"
    REPLACE = "replace"


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ToolCallStart:
    index: Annotated[int, Field(ge=0)]
    name: str
    call_id: str | None = None


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ToolCallDelta:
    index: Annotated[int, Field(ge=0)]
    arguments: str
    name: str
    call_id: str | None = None
    mode: ToolArgumentsMode = ToolArgumentsMode.APPEND


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ModelChunk:
    __hash__ = None
    text: str = ""
    reasoning: str = ""
    tool_call: ToolCall | None = None
    usage: ModelUsage | None = None
    stop_reason: StopReason | None = None
    tool_call_start: ToolCallStart | None = None
    tool_call_delta: ToolCallDelta | None = None
    diagnostic: ModelDiagnostic | None = None
    text_part: TextPartRef | None = field(default=None, kw_only=True)
    tool_call_candidate: ToolCall | None = field(default=None, kw_only=True)


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ModelInfo:
    name: NonEmptyText
    provider: NonEmptyText | None = field(default=None, kw_only=True)
    context_window: Annotated[int, Field(ge=1)] | None = None
    max_output: Annotated[int, Field(ge=1)] | None = None
    supports_images: bool = False
    supports_structured_output: bool = False
    provides_tool_search_hints: bool = field(default=False, kw_only=True)


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ModelResponse:
    __hash__ = None
    message: AssistantMessage
    usage: ModelUsage = field(default_factory=lambda: ModelUsage(0))
    stop_reason: StopReason = StopReason.END


class ModelStream(Protocol):
    def __aiter__(self) -> AsyncIterator[ModelChunk]: ...
    async def __anext__(self) -> ModelChunk: ...

    @property
    def usage(self) -> ModelUsage | None:
        """Cumulative usage so far, available after interruption; None if unknown."""
        ...

    def response(self) -> ModelResponse:
        """Return the final response after the stream has been fully consumed."""
        ...


@runtime_checkable
class SupportsServerSideCompaction(Protocol):
    """Optional model capability for compaction inside ordinary response requests."""

    @property
    def supports_server_compaction(self) -> bool:
        """Report support for this adapter and model without a provider request."""
        ...

    def prepare_server_compaction(
        self, request: ModelRequest, *, threshold_tokens: int
    ) -> ModelRequest:
        """Configure the request and its replay window on a supporting model.

        Keep the session history intact. The adapter owns replay of opaque provider state.
        """
        ...


@runtime_checkable
class SupportsNativeCompaction(Protocol):
    """Optional model capability for compacting a conversation when asked to."""

    @property
    def supports_native_compaction(self) -> bool:
        """Report support for this adapter and model without a provider request."""
        ...

    async def compact(self, request: ModelRequest) -> ModelResponse:
        """Compact the request's messages into one assistant message that replaces them.

        Its provider state holds what the provider reads back. Its content is the readable
        summary, or a note that only this model can read the result.
        """
        ...


@runtime_checkable
class Model(Protocol):
    @property
    def info(self) -> ModelInfo:
        """Describe the model identity, capabilities and context window."""
        ...

    @property
    def settings(self) -> GenerationSettings:
        """Immutable defaults, resolved into each request before execution."""
        ...

    async def request(self, request: ModelRequest) -> ModelResponse:
        """Execute one request using its resolved settings and return the complete response."""
        ...

    def stream(self, request: ModelRequest) -> AbstractAsyncContextManager[ModelStream]:
        """Own a streaming request until context exit, including interruption cleanup."""
        ...
