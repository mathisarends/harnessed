from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal

from harnessed.errors import (
    AuthError,
    ContextLengthExceeded,
    InvalidRequest,
    ProviderError,
    ProviderUnavailable,
    RateLimited,
)
from harnessed.models.assistant_text import AssistantTextBuffer
from harnessed.models.messages import (
    AssistantMessage,
    ContentPart,
    ImageReference,
    MalformedArguments,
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

from .decisions import ask_without_text, hand_off, opening_instructions, output_purpose

if TYPE_CHECKING:
    from pydantic_ai import ImageUrl as NativeImageUrl
    from pydantic_ai import ModelAPIError
    from pydantic_ai import ModelMessage as NativeMessage
    from pydantic_ai import ModelRequest as NativeRequest
    from pydantic_ai import ModelResponse as NativeResponse
    from pydantic_ai import RequestUsage as NativeUsage
    from pydantic_ai import ToolCallPart as NativeToolCall
    from pydantic_ai import ToolDefinition as NativeToolDefinition
    from pydantic_ai.messages import ToolSearchReturnPart as NativeSearchReturn
    from pydantic_ai.models import Model as NativeModel
    from pydantic_ai.models import ModelRequestParameters
    from pydantic_ai.native_tools import AbstractNativeTool


def history(
    request: ModelRequest,
    info: ModelInfo,
    *,
    responses_api: bool,
    instructions_apart: bool = False,
) -> list[NativeMessage]:
    """Translate the request's messages into PydanticAI's history.

    ``instructions_apart`` leaves out the system messages that open the request,
    for a model that receives them as instructions through ``request_parameters``.
    """
    from pydantic_ai import messages as native

    history: list[NativeMessage] = []
    messages = request.messages
    if instructions_apart or responses_api:
        opening = opening_instructions(request)
        messages = messages[len(opening) :]
        if opening and not instructions_apart:
            # Responses keeps only the first native request's system parts across compaction.
            parts = [native.SystemPromptPart(message.text) for message in opening]
            history.append(native.ModelRequest(parts))
    calls: dict[str, str] = {}
    for message in request.messages:
        for call in message.tool_calls:
            calls[call.id] = call.name
    searching = _searches_tools(request)
    searches = frozenset(
        call_id for call_id, name in calls.items() if searching and name == _SEARCH_TOOLS
    )
    for message in messages:
        if message.role == Role.ASSISTANT:
            state = message.provider_state
            if state is not None:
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
        elif message.role == Role.SYSTEM:
            history.append(native.ModelRequest([native.SystemPromptPart(message.text)]))
        elif message.role == Role.TOOL:
            history.append(_tool_return(message, calls, searches, responses_api=responses_api))
        else:
            content = _content(message.content)
            history.append(native.ModelRequest([native.UserPromptPart(content)]))
    return history


def server_window(request: ModelRequest, info: ModelInfo, model: NativeModel) -> ModelRequest:
    """Budget only the stateless window that Responses will replay after compaction."""
    from pydantic_ai import messages as native

    for index in reversed(range(len(request.messages))):
        message = request.messages[index]
        state = message.provider_state
        if not isinstance(message, AssistantMessage) or state is None:
            continue
        if not any(part.get("part_kind") == "compaction" for part in state.data.get("parts", ())):
            continue
        response = _restored_response(message, state, info, responses_api=True)
        for part in response.parts:
            if (
                isinstance(part, native.CompactionPart)
                and part.provider_details
                and part.provider_details.get("encrypted_content")
                and model.accepts_stateless_artifacts(response, part)
            ):
                # Keep the entire signed response. PydanticAI trims within it on the wire.
                messages = (*opening_instructions(request), *request.messages[index:])
                return replace(request, messages=messages)
    return request


def request_parameters(
    request: ModelRequest,
    *,
    native_output: bool = False,
    native_tools: Sequence[AbstractNativeTool] = (),
    text_output: bool = True,
) -> ModelRequestParameters:
    """Translate tools and the output contract into PydanticAI's request parameters.

    ``text_output=False`` is for a model that answers typed questions and writes
    no text, such as a decision model. Its output type is the only way to end a
    turn, and it reads the request's opening system messages as instructions.
    """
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
                    description=None if text_output else output_purpose(schema),
                    parameters_json_schema=to_dict(schema.json_schema),
                    kind="output",
                )
            ]
            parameters.allow_text_output = False
    if not text_output:
        ask_without_text(parameters, request)
    return parameters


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
                calls.append(_tool_call(part))
            case native.NativeToolCallPart() | native.NativeToolReturnPart():
                # The provider already executed these; provider_state keeps them for replay.
                continue
            case native.CompactionPart() if responses_api:
                # The encrypted item belongs only in provider_state, never in answer text.
                if not part.provider_details or not part.provider_details.get("encrypted_content"):
                    raise ProviderError("Incomplete OpenAI Responses compaction item")
                continue
            case _:
                raise ProviderError(f"Unsupported response part: {type(part).__name__}")
    raw = native.ModelMessagesTypeAdapter.dump_python([response], mode="json")[0]
    if info.provider is None:
        raise ProviderError("PydanticAI responses require a provider identity")
    content = text.content()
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
        # Native calls finish inside the response; nothing is left to execute.
        reason = StopReason.END
    return ModelResponse(
        message,
        model_usage(response.usage),
        reason,
    )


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
    handed_off = hand_off(error)
    if handed_off is not None:
        return handed_off
    return _provider_failure(error)


def _provider_failure(error: ModelAPIError) -> ProviderError:
    """Classify a failed provider request by its native type or HTTP status."""
    from pydantic_ai import exceptions as native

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


def _function_tool(tool: ToolDefinition) -> NativeToolDefinition:
    from pydantic_ai import ToolDefinition as NativeToolDefinition

    return NativeToolDefinition(
        name=tool.name,
        description=tool.description,
        parameters_json_schema=to_dict(tool.parameters),
    )


def _searches_tools(request: ModelRequest) -> bool:
    """Whether the request defers tools behind the search tool PydanticAI knows by name."""
    search = request.tool_search
    return search is not None and search.name == _SEARCH_TOOLS


def _tool_search_parameters(
    request: ModelRequest,
    tools: Sequence[ToolDefinition],
    native_tools: Sequence[AbstractNativeTool],
) -> ModelRequestParameters:
    """Declare deferred tools behind the provider's tool search, revealed through the history.

    Harnessed runs the search itself, so the native tool uses PydanticAI's custom
    strategy. Deferred tools keep their declaration order behind the visible ones.
    Providers that withhold schemas then receive the same tools on every request,
    and providers that add a tool when it is revealed receive a deterministic list
    that stays the same until the next reveal.
    """
    from pydantic_ai.capabilities import ToolSearch
    from pydantic_ai.models import ModelRequestParameters
    from pydantic_ai.native_tools import AbstractNativeTool

    # The capability's client-executed strategy is the public way to obtain the
    # framework's native tool search entry; its search function never runs here.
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


def _restored_response(
    message: AssistantMessage, state: ProviderState, info: ModelInfo, *, responses_api: bool
) -> NativeResponse:
    """Replay the original signed response, rejecting edits and foreign provider state."""
    from pydantic_ai import messages as native

    if (
        state.format != "pydantic-ai.response"
        or state.version not in (1, 2)
        or state.provider != info.provider
        or state.model != info.name
    ):
        raise InvalidRequest(
            "Incompatible provider_state format or originating model; clear "
            "provider_state explicitly to discard the original signed response"
        )
    restored = native.ModelMessagesTypeAdapter.validate_json(
        json.dumps([to_dict(state.data)], allow_nan=False)
    )[0]
    if not isinstance(restored, native.ModelResponse):
        raise ValueError("Assistant provider state must contain a response")
    original = model_response(restored, info, responses_api=responses_api).message
    content = original.content
    if state.version == 1 and not isinstance(content, str):
        # Older sessions stored only the concatenation of the native text parts.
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
    # Only native state carries the provider's reasoning signatures. Neutral
    # partial/synthetic reasoning remains in the audit log, never replayed unsigned.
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
    return native.ModelResponse(parts)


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
    # Responses pairs a native search call with a native search output even on error.
    # Other providers keep the ordinary error result, which preserves their error signaling.
    if message.tool_call_id in searches and (outcome == "success" or responses_api):
        returned = _search_return(message, outcome=outcome)
        return native.ModelRequest([returned])
    return native.ModelRequest(
        [
            native.ToolReturnPart(
                calls.get(message.tool_call_id or "", "unknown_tool"),
                _content(message.content),
                message.tool_call_id or "",
                outcome=outcome,
            )
        ]
    )


def _search_return(
    message: ToolMessage, *, outcome: Literal["denied", "failed", "success"]
) -> NativeSearchReturn:
    """Carry a search result as the provider's reveal; the names alone unhide the schemas."""
    from pydantic_ai import messages as native

    revealed = message.revealed_tools if outcome == "success" else ()
    content: native.ToolSearchReturnContent = {
        "discovered_tools": [{"name": tool} for tool in revealed]
    }
    if not revealed:
        content["message"] = message.text
    return native.ToolSearchReturnPart(
        content=content, tool_call_id=message.tool_call_id, outcome=outcome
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


def _tool_call(part: NativeToolCall) -> ToolCall:
    # Native convenience serializers may wrap invalid JSON in an ordinary
    # object. Validate the original payload so it cannot become executable.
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


_SEARCH_TOOLS = "search_tools"
_TOOL_SEARCH_KIND = "tool-search"

_STOP_REASONS = {
    "stop": StopReason.END,
    "length": StopReason.MAX_TOKENS,
    "tool_call": StopReason.TOOL_CALLS,
    "content_filter": StopReason.CONTENT_FILTER,
    "error": StopReason.ERROR,
}
