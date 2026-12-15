"""Provider-independent model contracts; optional integrations live in harnessed.models."""

from collections.abc import AsyncIterator, Iterable
from contextlib import AbstractAsyncContextManager
from dataclasses import field, replace
from enum import StrEnum
from typing import Annotated, Protocol, Self, runtime_checkable

from pydantic import Field
from pydantic.dataclasses import dataclass

from .diagnostics import ModelDiagnostic
from .messages import AssistantMessage, Message, TextPartRef, ToolCall, ToolMessage
from .values import VALUE_CONFIG, JSONMapping, NonEmptyText


@dataclass(frozen=True, slots=True, kw_only=True, config=VALUE_CONFIG)
class GenerationSettings:
    """Immutable model defaults or per-turn overrides; None inherits a default.

    Provider-specific JSON options are an explicit integration boundary. Common
    fields have one canonical location and cannot also appear in provider_options.
    """

    __hash__ = None
    max_tokens: Annotated[int, Field(ge=1)] | None = None
    temperature: Annotated[float, Field(ge=0)] | None = None
    provider_options: JSONMapping = field(default_factory=dict)

    def __post_init__(self) -> None:
        if {"max_tokens", "temperature"} & self.provider_options.keys():
            raise ValueError("Use the typed generation fields for max_tokens and temperature")

    def override(self, settings: Self | None) -> Self:
        """Merge explicitly supplied values without mutating either configuration."""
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
    MAX_STEPS = "max_steps"
    TOKEN_BUDGET = "token_budget"
    TIMEOUT = "timeout"
    STOPPED = "stopped"
    ABORTED = "aborted"
    DISCARDED = "discarded"
    REJECTED = "rejected"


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


class ToolKind(StrEnum):
    """What a tool definition is to the model transport, independent of its name."""

    FUNCTION = "function"
    TOOL_SEARCH = "tool_search"


@dataclass(frozen=True, config=VALUE_CONFIG)
class ToolDefinition:
    """One tool as the model sees it.

    ``deferred`` asks the transport to declare the tool without its schema until
    a tool search result reveals it. It only takes effect in a request that also
    carries a ``TOOL_SEARCH`` definition; otherwise the tool is sent in full.
    """

    __hash__ = None
    name: NonEmptyText
    description: str
    parameters: JSONMapping
    deferred: bool = field(default=False, kw_only=True)
    kind: ToolKind = field(default=ToolKind.FUNCTION, kw_only=True)


@dataclass(frozen=True, config=VALUE_CONFIG)
class OutputSchema:
    """A serializable response contract; Python output types stay in the host."""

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
    """Whether the response to one request must call a tool, independent of the provider.

    ``auto()`` leaves the choice to the model. ``any_tool()`` requires a call to
    one of the request's tools and rules out plain text and the final answer of
    an output type. ``no_tool()`` rules out tool calls; the final answer of an
    output type stays possible. ``tool(name)`` requires a call to that tool.

    Model adapters translate the requirement into the provider's tool choice and
    send the request's tools unchanged, so the tool definitions stay in the
    cached prompt prefix.
    """

    mode: ToolRequirementMode = ToolRequirementMode.AUTO
    name: NonEmptyText | None = None

    def __post_init__(self) -> None:
        if (self.mode is ToolRequirementMode.TOOL) != (self.name is not None):
            raise ValueError("A tool requirement names a tool exactly when its mode is TOOL")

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


@dataclass(frozen=True, config=VALUE_CONFIG)
class ModelRequest:
    __hash__ = None
    messages: tuple[Message, ...]
    tools: tuple[ToolDefinition, ...] = ()
    settings: GenerationSettings = field(default_factory=GenerationSettings)
    output_schema: OutputSchema | None = None
    tool_requirement: ToolRequirement = field(default_factory=ToolRequirement, kw_only=True)

    def __post_init__(self) -> None:
        _check_requirement(self.tool_requirement, self.tools)

    @property
    def tool_search(self) -> ToolDefinition | None:
        """The tool search definition when this request defers any tool, else None."""
        if not any(tool.deferred for tool in self.tools):
            return None
        return next((tool for tool in self.tools if tool.kind is ToolKind.TOOL_SEARCH), None)

    @property
    def revealed_tools(self) -> tuple[str, ...]:
        """Deferred tools that tool search results in these messages revealed.

        Names keep the order of their first reveal and are limited to deferred
        definitions of this request. The value follows from the messages alone,
        so a compaction that summarizes a search result hides its tools again.
        """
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
        """Return a request with one more message, retaining all other fields.

        This does not mutate this request or append to the session's history.
        """
        return replace(self, messages=(*self.messages, message))


def _check_requirement(requirement: ToolRequirement, tools: tuple[ToolDefinition, ...]) -> None:
    """Reject a requirement that no response to these tools could meet."""
    if requirement.mode is ToolRequirementMode.ANY and not tools:
        raise ValueError("A request that requires a tool call needs tools")
    if requirement.mode is ToolRequirementMode.TOOL and all(
        tool.name != requirement.name for tool in tools
    ):
        raise ValueError(f"The required tool {requirement.name!r} is not among the request's tools")


def resolve_request_settings(request: ModelRequest, defaults: GenerationSettings) -> ModelRequest:
    """Resolve defaults before compaction, budgeting, audit and execution."""
    return replace(request, settings=defaults.override(request.settings))


@dataclass(frozen=True, config=VALUE_CONFIG)
class ModelUsage:
    """Provider-neutral counters of one or more model requests.

    ``input_tokens`` counts all input, including cache reads and writes; the cache
    counters are subsets of it, and ``cache_write_1h_tokens`` is the part of
    ``cache_write_tokens`` written with a one-hour lifetime. ``cost`` is in US
    dollars. ``None`` marks a counter or cost that is unknown.
    """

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
            raise ValueError("cache_write_1h_tokens must be part of cache_write_tokens")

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

    def optional[N: (int, float)](counts: Iterable[N | None]) -> N | None:
        values = iter(counts)
        total = next(values, None)
        if total is None:
            return None
        for value in values:
            if value is None:
                return None
            total += value
        return total

    input_tokens = sum(value.input_tokens for value in values)
    output_tokens = sum(value.output_tokens for value in values)
    return ModelUsage(
        input_tokens,
        output_tokens,
        optional(value.cache_read_tokens for value in values),
        optional(value.cache_write_tokens for value in values),
        optional(value.reasoning_tokens for value in values),
        optional(value.cost for value in values),
        cache_write_1h_tokens=optional(value.cache_write_1h_tokens for value in values),
    )


class ToolArgumentsMode(StrEnum):
    APPEND = "append"
    REPLACE = "replace"


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ToolCallStart:
    """Start or replace a preview at a response-local part index."""

    index: Annotated[int, Field(ge=0)]
    name: str
    call_id: str | None = None


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ToolCallDelta:
    """Unvalidated argument text, with the current name and provider call ID.

    APPEND adds a JSON fragment; REPLACE supplies a complete snapshot, used for
    providers that stream object patches. Neither form authorizes execution.
    """

    index: Annotated[int, Field(ge=0)]
    arguments: str
    name: str
    call_id: str | None = None
    mode: ToolArgumentsMode = ToolArgumentsMode.APPEND


@dataclass(frozen=True, config=VALUE_CONFIG)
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


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ModelInfo:
    """The identity and capabilities of a configured model.

    ``supports_text_output`` is false for a model that only answers typed
    questions. The runtime then ends a turn at a reserved summary instead of
    asking for text.
    """

    name: NonEmptyText
    provider: NonEmptyText | None = field(default=None, kw_only=True)
    context_window: Annotated[int, Field(ge=1)] | None = None
    max_output: Annotated[int, Field(ge=1)] | None = None
    supports_images: bool = False
    supports_structured_output: bool = False
    supports_text_output: bool = field(default=True, kw_only=True)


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
