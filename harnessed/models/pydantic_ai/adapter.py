from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import replace
from types import TracebackType
from typing import TYPE_CHECKING, Self

from harnessed.errors import ConfigError
from harnessed.models.model import (
    GenerationSettings,
    ModelInfo,
    ModelRequest,
    ModelResponse,
    ModelStream,
    resolve_request_settings,
)
from harnessed.models.values import to_dict

from .caching import CacheLayout
from .conversion import (
    history,
    model_response,
    provider_error,
    request_parameters,
    server_window,
)
from .streaming import NativeStream
from .tool_choice import tool_choice, without_requirement

if TYPE_CHECKING:
    from pydantic_ai import (
        ModelMessage as NativeMessage,
        ModelResponse as NativeResponse,
        ModelSettings as NativeSettings,
    )
    from pydantic_ai.models import Model as NativeModel, ModelRequestParameters, StreamedResponse
    from pydantic_ai.models.openai import OpenAIResponsesModel
    from pydantic_ai.native_tools import AbstractNativeTool

_COMPACTING_OPENAI = frozenset({"openai", "azure"})


class PydanticAIModel:
    def __init__(
        self,
        model: str | NativeModel,
        *,
        settings: GenerationSettings | None = None,
        context_window: int | None = None,
        native_tools: Sequence[AbstractNativeTool] = (),
    ) -> None:
        self._native = _resolve_model(model)
        _validate_context_window(context_window)
        self.native_tools = _native_tools(native_tools)
        self._generation_settings = _generation_settings(self._native, settings)
        self._responses_model = _openai_responses(self._native)
        self._info = _model_info(
            self._native,
            context_window=context_window,
            responses_api=self._responses_model is not None,
        )

    async def __aenter__(self) -> Self:
        await self._native.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> bool | None:
        return await self._native.__aexit__(exc_type, exc_val, exc_tb)

    @property
    def info(self) -> ModelInfo:
        return self._info

    @property
    def settings(self) -> GenerationSettings:
        return self._generation_settings

    @property
    def supports_server_compaction(self) -> bool:
        if self._responses_model is None:
            return False
        unsupported = self._responses_model.profile.get("openai_unsupported_model_settings", ())
        return "openai_context_management" not in unsupported

    def prepare_server_compaction(
        self, request: ModelRequest, *, threshold_tokens: int
    ) -> ModelRequest:
        if not self.supports_server_compaction:
            raise ConfigError("ServerSideCompaction requires a compatible OpenAI Responses model")
        options = request.settings.provider_options
        if "openai_context_management" in options:
            raise ConfigError("Choose ServerSideCompaction or openai_context_management")
        management = [{"type": "compaction", "compact_threshold": threshold_tokens}]
        settings = replace(
            request.settings,
            provider_options={**options, "openai_context_management": management},
        )
        chained = options.get("openai_previous_response_id") or options.get(
            "openai_conversation_id"
        )
        if not chained and options.get("openai_transport") != "websocket":
            request = server_window(request, self.info, self._native)
        return replace(request, settings=settings)

    @property
    def supports_native_compaction(self) -> bool:
        if self._responses_model is not None:
            return self.supports_server_compaction and self.info.provider in _COMPACTING_OPENAI
        return bool(self._native.profile.get("anthropic_supports_on_demand_compaction"))

    async def compact(self, request: ModelRequest) -> ModelResponse:
        if not self.supports_native_compaction:
            raise ConfigError(f"{self.info.name!r} cannot compact a conversation on request")
        return await self._exchange(self._compact, request)

    async def request(self, request: ModelRequest) -> ModelResponse:
        return await self._exchange(self._respond, request)

    async def _exchange(
        self, send: Callable[[ModelRequest], Awaitable[NativeResponse]], request: ModelRequest
    ) -> ModelResponse:
        try:
            async with self:
                native = await send(request)
                return model_response(
                    native, self.info, responses_api=self._responses_model is not None
                )
        except Exception as error:
            mapped = provider_error(error)
            if mapped is not None:
                raise mapped from error
            raise

    async def _compact(self, request: ModelRequest) -> NativeResponse:
        from pydantic_ai import ModelRequestContext

        context = ModelRequestContext(
            model=self._native,
            messages=self._history(request),
            model_settings=self._settings(request),
            model_request_parameters=self._parameters(request),
        )
        return await self._native.compact_messages(context)

    async def _respond(self, request: ModelRequest) -> NativeResponse:
        from pydantic_ai import ModelAPIError, UserError

        try:
            return await self._model_request(request)
        except (UserError, ModelAPIError) as error:
            relaxed = without_requirement(request, error)
            if relaxed is None:
                raise
        return await self._model_request(relaxed)

    async def _model_request(self, request: ModelRequest) -> NativeResponse:
        from pydantic_ai.direct import model_request

        return await model_request(
            self._native,
            self._history(request),
            model_settings=self._settings(request),
            model_request_parameters=self._parameters(request),
            instrument=False,
        )

    async def _open_stream(self, stack: AsyncExitStack, request: ModelRequest) -> StreamedResponse:
        from pydantic_ai import ModelAPIError, UserError

        try:
            return await stack.enter_async_context(self._model_stream(request))
        except (UserError, ModelAPIError) as error:
            relaxed = without_requirement(request, error)
            if relaxed is None:
                raise
        return await stack.enter_async_context(self._model_stream(relaxed))

    def _model_stream(self, request: ModelRequest) -> AbstractAsyncContextManager[StreamedResponse]:
        from pydantic_ai.direct import model_request_stream

        return model_request_stream(
            self._native,
            self._history(request),
            model_settings=self._settings(request),
            model_request_parameters=self._parameters(request),
            instrument=False,
        )

    def _settings(self, request: ModelRequest) -> NativeSettings:
        effective = resolve_request_settings(request, self.settings).settings
        settings = to_dict(effective.provider_options)
        cache = CacheLayout.of(request, effective.provider_options).setting
        if cache is not None:
            settings["cache"] = cache
        if effective.max_tokens is not None:
            settings["max_tokens"] = effective.max_tokens
        if effective.temperature is not None:
            settings["temperature"] = effective.temperature
        choice = tool_choice(request.tool_requirement)
        if choice is not None:
            settings["tool_choice"] = choice
        return settings

    def _history(self, request: ModelRequest) -> list[NativeMessage]:
        options = resolve_request_settings(request, self.settings).settings.provider_options
        messages = history(
            request,
            self.info,
            CacheLayout.of(request, options),
            responses_api=self._responses_model is not None,
        )
        return self._native.prepare_messages(messages, self._parameters(request))

    def _parameters(self, request: ModelRequest) -> ModelRequestParameters:
        return request_parameters(
            request,
            native_output=self.info.supports_structured_output,
            native_tools=self.native_tools,
        )

    @asynccontextmanager
    async def stream(self, request: ModelRequest) -> AsyncGenerator[ModelStream, None]:
        try:
            async with self, AsyncExitStack() as stack:
                native = await self._open_stream(stack, request)
                yield NativeStream(
                    native, self.info, responses_api=self._responses_model is not None
                )
        except Exception as error:
            mapped = provider_error(error)
            if mapped is not None:
                raise mapped from error
            raise


def _resolve_model(model: str | NativeModel) -> NativeModel:
    try:
        from pydantic_ai.models import infer_model
    except ImportError as exc:
        raise ConfigError(
            f"Install the provider extra: uv add 'harnessed[{_extra(model)}]'"
        ) from exc
    try:
        return infer_model(model)
    except ImportError as exc:
        raise ConfigError(
            f"Install the provider extra: uv add 'harnessed[{_extra(model)}]'"
        ) from exc
    except Exception as exc:
        raise ConfigError(f"Unable to configure model: {exc}") from exc


def _validate_context_window(context_window: int | None) -> None:
    if context_window is not None and (type(context_window) is not int or context_window < 1):
        raise ConfigError("context_window must be a positive integer")


def _openai_responses(model: NativeModel) -> OpenAIResponsesModel | None:
    try:
        from pydantic_ai.models.openai import OpenAIResponsesModel
    except ImportError:
        return None
    return model if isinstance(model, OpenAIResponsesModel) else None


def _native_tools(tools: Sequence[AbstractNativeTool]) -> tuple[AbstractNativeTool, ...]:
    from pydantic_ai.native_tools import AbstractNativeTool

    if isinstance(tools, AbstractNativeTool) or not all(
        isinstance(item, AbstractNativeTool) for item in tools
    ):
        raise ConfigError("native_tools must be a sequence of PydanticAI native tools")
    return tuple(tools)


def _generation_settings(
    model: NativeModel, settings: GenerationSettings | None
) -> GenerationSettings:
    defaults = model.settings
    if defaults is None:
        defaults = {}
    native_settings = dict(defaults)
    provider_options = {
        key: value
        for key, value in native_settings.items()
        if key not in ("max_tokens", "temperature")
    }
    configured = GenerationSettings(
        max_tokens=defaults.get("max_tokens"),
        temperature=defaults.get("temperature"),
        provider_options=provider_options,
    )
    return configured.override(settings)


def _model_info(
    model: NativeModel, *, context_window: int | None, responses_api: bool
) -> ModelInfo:
    profile = model.profile
    provides_hints = (
        responses_api
        and model.tool_deferral_mode == "with_tool_search"
        and any(tool.kind == "tool_search" for tool in profile.get("supported_native_tools", ()))
    )
    return ModelInfo(
        name=model.model_name,
        provider=model.system,
        context_window=(
            context_window if context_window is not None else profile.get("context_window")
        ),
        supports_images=bool(profile.get("supports_image_input")),
        supports_structured_output=bool(profile.get("supports_json_schema_output")),
        provides_tool_search_hints=provides_hints,
    )


def _extra(model: object) -> str:
    provider = model.split(":", 1)[0] if isinstance(model, str) else "openai"
    if provider == "anthropic":
        return "anthropic"
    if provider in ("google", "google-gla", "google-vertex"):
        return "google"
    return "openai"
