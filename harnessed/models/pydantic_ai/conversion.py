from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from harnessed.errors import (
    AuthError,
    ContextLengthExceeded,
    InvalidRequest,
    ProviderError,
    ProviderUnavailable,
    RateLimited,
    RecordError,
)
from harnessed.models.assistant_text import AssistantTextBuffer
from harnessed.models.messages import (
    AssistantMessage,
    ContentPart,
    ImageReference,
    MalformedArguments,
    Message,
    ProviderState,
    Role,
    TextPart,
    TextPartRef,
    TextPurpose,
    ToolCall,
    ToolMessage,
    ToolStatus,
)
from harnessed.models.model import (
    ModelInfo,
    ModelRequest,
    ModelResponse,
    ModelUsage,
    OutputMode,
    StopReason,
    ToolDefinition,
    ToolKind,
)
from harnessed.models.values import to_dict

from .caching import CacheLayout

if TYPE_CHECKING:
    from pydantic_ai import (
        ImageUrl as NativeImageUrl,
        ModelMessage as NativeMessage,
        ModelRequest as NativeRequest,
        ModelResponse as NativeResponse,
        RequestUsage as NativeUsage,
        ToolCallPart as NativeToolCall,
        ToolDefinition as NativeToolDefinition,
    )
    from pydantic_ai.messages import CompactionPart, ToolSearchReturnPart as NativeSearchReturn
    from pydantic_ai.models import Model as NativeModel, ModelRequestParameters
    from pydantic_ai.native_tools import AbstractNativeTool


_HISTORY_TIMESTAMP = datetime(1970, 1, 1, tzinfo=UTC)
_SEARCH_TOOLS = "search_tools"
_TOOL_SEARCH_KIND = "tool-search"
_OPAQUE_COMPACTION = (
    "The earlier conversation was compacted into a form that only the model that wrote it can read."
)


def history(
    request: ModelRequest, info: ModelInfo, caching: CacheLayout, *, responses_api: bool
) -> list[NativeMessage]:
    from pydantic_ai import messages as native

    history: list[NativeMessage] = []
    opening = opening_instructions(request)
    messages = request.messages[len(opening) :]
    if opening:
        parts = [
            native.SystemPromptPart(message.text, timestamp=_HISTORY_TIMESTAMP)
            for message in opening
        ]
        history.append(native.ModelRequest(parts))
    calls: dict[str, str] = {}
    for message in request.messages:
        for call in message.tool_calls:
            calls[call.id] = call.name
    searching = _searches_tools(request)
    searches = frozenset(
        call_id for call_id, name in calls.items() if searching and name == _SEARCH_TOOLS
    )
    for index, message in enumerate(messages, start=len(opening)):
        if message.type == Role.ASSISTANT:
            state = message.provider_state
            if state is not None and _replayable(state, info):
                history.append(
                    _restored_response(message, state, info, responses_api=responses_api)
                )
            else:
                history.append(
                    _unsigned_response(
                        message,
                        searches,
                        responses_provider=info.provider if responses_api else None,
                    )
                )
        elif message.type == Role.SYSTEM:
            scope = "request" if index >= caching.reminders else "conversation"
            instruction = native.SystemPromptPart(
                message.text, timestamp=_HISTORY_TIMESTAMP, scope=scope
            )
            history.append(native.ModelRequest([instruction]))
        elif message.type == Role.TOOL:
            history.append(_tool_return(message, calls, searches, responses_api=responses_api))
        else:
            content = _content(message.content)
            if index == caching.cache_point:
                parts = [content] if isinstance(content, str) else content
                content = [native.CachePoint(), *parts]
            history.append(
                native.ModelRequest([native.UserPromptPart(content, timestamp=_HISTORY_TIMESTAMP)])
            )
    return history


def server_window(request: ModelRequest, info: ModelInfo, model: NativeModel) -> ModelRequest:
    from pydantic_ai import messages as native

    for index in reversed(range(len(request.messages))):
        message = request.messages[index]
        state = message.provider_state
        if not isinstance(message, AssistantMessage) or state is None:
            continue
        if not _replayable(state, info):
            continue
        if not any(part.get("part_kind") == "compaction" for part in state.data.get("parts", ())):
            continue
        response = _restored_response(message, state, info, responses_api=True)
        for part in response.parts:
            if not isinstance(part, native.CompactionPart) or not part.provider_details:
                continue
            encrypted = part.provider_details.get("encrypted_content")
            if encrypted and model.accepts_stateless_artifacts(response, part):
                instructions = tuple(
                    earlier for earlier in request.messages[:index] if earlier.type == Role.SYSTEM
                )
                return replace(request, messages=(*instructions, *request.messages[index:]))
    return request


def opening_instructions(request: ModelRequest) -> tuple[Message, ...]:
    opening: list[Message] = []
    for message in request.messages:
        if message.type != Role.SYSTEM:
            break
        opening.append(message)
    return tuple(opening)


def request_parameters(
    request: ModelRequest,
    *,
    native_output: bool = False,
    native_tools: Sequence[AbstractNativeTool] = (),
) -> ModelRequestParameters:
    from pydantic_ai import ToolDefinition as NativeToolDefinition
    from pydantic_ai.models import ModelRequestParameters
    from pydantic_ai.output import OutputObjectDefinition

    schema = request.output_schema
    if schema is None:
        mode = "text"
    elif schema.mode == OutputMode.AUTO:
        mode = OutputMode.NATIVE if native_output else OutputMode.TOOL
    else:
        mode = schema.mode
    tools = [tool for tool in request.tools if schema is None or tool.name != "final_answer"]
    if not _searches_tools(request):
        function_tools = [_function_tool(tool) for tool in tools]
        parameters = ModelRequestParameters(
            function_tools=function_tools,
            native_tools=list(native_tools),
        )
    else:
        parameters = _tool_search_parameters(request, tools, native_tools)
    if schema is not None:
        match mode:
            case OutputMode.NATIVE:
                parameters.output_mode = "native"
            case OutputMode.TOOL:
                parameters.output_mode = "tool"
            case _:
                parameters.output_mode = "text"
        if mode == OutputMode.NATIVE:
            parameters.output_object = OutputObjectDefinition(
                json_schema=to_dict(schema.json_schema), name=schema.name
            )
        else:
            parameters.output_tools = [
                NativeToolDefinition(
                    name="final_answer",
                    parameters_json_schema=to_dict(schema.json_schema),
                    kind="output",
                )
            ]
            parameters.allow_text_output = False
    return parameters


def model_response(
    response: NativeResponse, info: ModelInfo, *, responses_api: bool
) -> ModelResponse:
    from pydantic_ai import messages as native

    text = AssistantTextBuffer()
    thinking, calls = [], []
    for index, part in enumerate(response.parts):
        match part:
            case native.TextPart():
                ref = text_part_ref(index, part.provider_details, responses_api=responses_api)
                text.append(part.content, ref)
            case native.ThinkingPart():
                thinking.append(part.content)
            case native.ToolCallPart():
                calls.append(tool_call(part))
            case native.NativeToolCallPart() | native.NativeToolReturnPart():
                continue
            case native.CompactionPart() if responses_api or len(response.parts) == 1:
                _check_compaction(part, responses_api=responses_api)
            case _:
                raise ProviderError(f"Unsupported response part: {type(part).__name__}")
    raw = native.ModelMessagesTypeAdapter.dump_python([response], mode="json")[0]
    if info.provider is None:
        raise ProviderError("PydanticAI responses require a provider identity")
    content = text.content()
    compaction = _replacing_compaction(response, responses_api=responses_api)
    if compaction is not None:
        content = compaction.content or _OPAQUE_COMPACTION
    message = AssistantMessage(
        content,
        tuple(calls),
        reasoning="".join(thinking),
        provider_state=ProviderState(
            format="pydantic-ai.response",
            version=1 if isinstance(content, str) else 2,
            provider=info.provider,
            model=info.name,
            data=raw,
        ),
    )
    reason = _STOP_REASONS.get(
        response.finish_reason or "", StopReason.TOOL_CALLS if calls else StopReason.END
    )
    if reason is StopReason.TOOL_CALLS and not calls:
        reason = StopReason.END
    return ModelResponse(
        message,
        model_usage(response.usage),
        reason,
    )


def text_part_ref(
    index: int, details: dict[str, Any] | None, *, responses_api: bool
) -> TextPartRef:
    purpose = None
    if responses_api and details is not None:
        match details.get("phase"):
            case "commentary":
                purpose = TextPurpose.PROGRESS
            case "final_answer":
                purpose = TextPurpose.ANSWER
    return TextPartRef(index, purpose)


def model_usage(usage: NativeUsage) -> ModelUsage:
    return ModelUsage(
        usage.input_tokens,
        usage.output_tokens,
        usage.cache_read_tokens,
        usage.cache_write_tokens,
        usage.details.get("reasoning_tokens"),
        float(usage.cost) if usage.cost is not None else None,
        cache_write_1h_tokens=usage.cache_write_1h_tokens,
    )


def provider_error(error: Exception) -> ProviderError | None:
    from pydantic_ai import exceptions as native

    if not isinstance(error, native.ModelAPIError):
        return None
    kind = ProviderError
    match error:
        case native.ModelContextWindowExceededError():
            kind = ContextLengthExceeded
        case native.ModelAuthenticationError():
            kind = AuthError
        case native.ModelRateLimitError():
            kind = RateLimited
        case native.ModelRequestRejectedError():
            kind = InvalidRequest
        case (
            native.ModelConnectionError()
            | native.ModelTimeoutError()
            | native.ModelUnavailableError()
            | native.ModelServerError()
            | native.ModelOverloadedError()
        ):
            kind = ProviderUnavailable
    if kind is ProviderError and isinstance(error, native.ModelHTTPError):
        status = error.status_code
        if status in (401, 403):
            kind = AuthError
        elif status == 429:
            kind = RateLimited
        elif status in (400, 413, 422):
            kind = (
                ContextLengthExceeded
                if error.provider_error_code == "context_length_exceeded"
                else InvalidRequest
            )
        elif status in (408, 504) or status >= 500:
            kind = ProviderUnavailable
    return kind(
        f"Model request failed: {type(error).__name__}",
        status_code=getattr(error, "status_code", None),
        body=str(getattr(error, "body", "")) or None,
        retry_after=getattr(error, "retry_after", None),
    )


def tool_call(part: NativeToolCall) -> ToolCall:
    raw = part.args if isinstance(part.args, str) else repr(part.args)
    try:
        if not isinstance(part.args, str):
            raw = json.dumps(part.args or {})
        return ToolCall(part.tool_name, json.loads(raw or "{}"), part.tool_call_id)
    except (ValueError, TypeError):
        return ToolCall(
            part.tool_name,
            {},
            part.tool_call_id,
            malformed=MalformedArguments(raw),
        )


def _searches_tools(request: ModelRequest) -> bool:
    search = request.tool_search
    return search is not None and search.name == _SEARCH_TOOLS


def _tool_search_parameters(
    request: ModelRequest,
    tools: Sequence[ToolDefinition],
    native_tools: Sequence[AbstractNativeTool],
) -> ModelRequestParameters:
    from pydantic_ai.capabilities import ToolSearch
    from pydantic_ai.models import ModelRequestParameters
    from pydantic_ai.native_tools import AbstractNativeTool

    search_tools = [
        tool
        for tool in ToolSearch(strategy="keywords").get_native_tools()
        if isinstance(tool, AbstractNativeTool)
    ]
    corpus = search_tools[0].unique_id
    function_tools = [_visible_tool(tool) for tool in tools if not tool.deferred]
    function_tools.extend(
        replace(_function_tool(tool), defer_loading=True, with_native=corpus)
        for tool in tools
        if tool.deferred
    )
    return ModelRequestParameters(
        function_tools=function_tools,
        native_tools=[*native_tools, *search_tools],
        revealed_tool_names=set(request.revealed_tools),
    )


def _visible_tool(tool: ToolDefinition) -> NativeToolDefinition:
    native = _function_tool(tool)
    if tool.kind is ToolKind.TOOL_SEARCH:
        return replace(native, tool_kind=_TOOL_SEARCH_KIND)
    return native


def _function_tool(tool: ToolDefinition) -> NativeToolDefinition:
    from pydantic_ai import ToolDefinition as NativeToolDefinition

    return NativeToolDefinition(
        name=tool.name,
        description=tool.description,
        parameters_json_schema=to_dict(tool.parameters),
    )


def _replacing_compaction(
    response: NativeResponse, *, responses_api: bool
) -> CompactionPart | None:
    from pydantic_ai import messages as native

    requested = not responses_api or (response.provider_details or {}).get("compaction")
    match response.parts:
        case [native.CompactionPart() as part] if requested:
            return part
        case _:
            return None


def _check_compaction(part: CompactionPart, *, responses_api: bool) -> None:
    details = part.provider_details or {}
    result = details.get("encrypted_content") if responses_api else part.content
    if not result:
        raise ProviderError("The provider returned an incomplete compaction")


def _replayable(state: ProviderState, info: ModelInfo) -> bool:
    known_format = state.format == "pydantic-ai.response" and state.version in (1, 2)
    return known_format and state.provider == info.provider and state.model == info.name


def _restored_response(
    message: AssistantMessage, state: ProviderState, info: ModelInfo, *, responses_api: bool
) -> NativeResponse:
    from pydantic_ai import messages as native

    restored = native.ModelMessagesTypeAdapter.validate_json(
        json.dumps([to_dict(state.data)], allow_nan=False)
    )[0]
    if not isinstance(restored, native.ModelResponse):
        raise RecordError("Assistant provider state must contain a response")
    original = model_response(restored, info, responses_api=responses_api).message
    content = original.content
    if state.version == 1 and not isinstance(content, str):
        content = "".join(part.text for part in content)
    if (
        message.content != content
        or message.tool_calls != original.tool_calls
        or message.reasoning != original.reasoning
    ):
        raise InvalidRequest(
            "Assistant message differs from its provider state; clear provider_state "
            "when editing history to discard the original signed response"
        )
    return restored


def _unsigned_response(
    message: AssistantMessage, searches: frozenset[str], *, responses_provider: str | None
) -> NativeResponse:
    from pydantic_ai import messages as native

    parts: list[native.ModelResponsePart] = []
    if isinstance(message.content, str):
        if message.content:
            parts.append(native.TextPart(message.content))
    else:
        for part in message.content:
            purpose = part.ref.purpose
            if purpose is not None and responses_provider is not None:
                phase = "commentary" if purpose is TextPurpose.PROGRESS else "final_answer"
                parts.append(
                    native.TextPart(
                        part.text,
                        provider_name=responses_provider,
                        provider_details={"phase": phase},
                    )
                )
            elif purpose is not TextPurpose.PROGRESS:
                parts.append(native.TextPart(part.text))
    for call in message.tool_calls:
        if call.malformed is not None:
            parts.append(native.ToolCallPart(call.name, call.malformed.text, call.id))
        elif call.id in searches:
            arguments = to_dict(call.arguments)
            parts.append(native.ToolSearchCallPart(args=arguments, tool_call_id=call.id))
        else:
            parts.append(native.ToolCallPart(call.name, to_dict(call.arguments), call.id))
    return native.ModelResponse(parts, timestamp=_HISTORY_TIMESTAMP)


def _tool_return(
    message: ToolMessage,
    calls: dict[str, str],
    searches: frozenset[str],
    *,
    responses_api: bool,
) -> NativeRequest:
    from pydantic_ai import messages as native

    if message.status == ToolStatus.DENIED:
        outcome = "denied"
    elif message.is_error:
        outcome = "failed"
    else:
        outcome = "success"
    if message.tool_call_id in searches and (outcome == "success" or responses_api):
        returned = _search_return(message, outcome=outcome)
        return native.ModelRequest([returned])
    return native.ModelRequest(
        [
            native.ToolReturnPart(
                calls.get(message.tool_call_id or "", "unknown_tool"),
                _content(message.content),
                message.tool_call_id or "",
                timestamp=_HISTORY_TIMESTAMP,
                outcome=outcome,
            )
        ]
    )


def _search_return(
    message: ToolMessage, *, outcome: Literal["denied", "failed", "success"]
) -> NativeSearchReturn:
    from pydantic_ai import messages as native

    revealed = message.revealed_tools if outcome == "success" else ()
    content: native.ToolSearchReturnContent = {
        "discovered_tools": [{"name": tool} for tool in revealed]
    }
    if not revealed:
        content["message"] = message.text
    return native.ToolSearchReturnPart(
        content=content,
        tool_call_id=message.tool_call_id,
        timestamp=_HISTORY_TIMESTAMP,
        outcome=outcome,
    )


def _content(content: str | tuple[ContentPart, ...]) -> str | list[str | NativeImageUrl]:
    from pydantic_ai import messages as native

    if isinstance(content, str):
        return content
    if any(isinstance(part, ImageReference) for part in content):
        raise InvalidRequest("Resolve stored image references before calling a model directly")
    parts: list[str | NativeImageUrl] = []
    for part in content:
        if isinstance(part, TextPart):
            parts.append(part.text)
        elif not isinstance(part, ImageReference):
            parts.append(
                native.ImageUrl(
                    part.url,
                    vendor_metadata={
                        "detail": "high" if part.detail == "original" else part.detail
                    },
                )
            )
    return parts


_STOP_REASONS = {
    "stop": StopReason.END,
    "length": StopReason.MAX_TOKENS,
    "tool_call": StopReason.TOOL_CALLS,
    "content_filter": StopReason.CONTENT_FILTER,
    "error": StopReason.ERROR,
}
