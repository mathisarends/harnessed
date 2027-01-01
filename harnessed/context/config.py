import inspect
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from copy import copy
from dataclasses import replace
from typing import Annotated, Self, override

from pydantic import AfterValidator, Field, InstanceOf
from pydantic.dataclasses import dataclass

from harnessed.errors import ConfigError
from harnessed.events import CompactionAppliedEvent
from harnessed.kernel import PluginScope, hook
from harnessed.models import VALUE_CONFIG, Model, ModelRequest, SupportsServerSideCompaction
from harnessed.plugin import PluginConfig
from harnessed.sessions.hooks import SessionOpened
from harnessed.tools import ToolRegistry, ToolSpec

from .budget import ContextBudget
from .compaction import (
    CompactionManager,
    CompactionPolicy,
    CompactionPrompt,
    CompactionSettings,
    Summarizer,
)
from .meter import ContextState
from .output_limit import ToolOutputLimit
from .strategy import ContextStrategy
from .tokens import TokenCounter

_DEFAULT_RATIO = 0.8
_COMPACTION_TOOL = ToolSpec(
    name="compact_context",
    description=(
        "Replace the earlier conversation with a summary before your next step. Call this when "
        "a piece of work is finished and the details that led to it are no longer needed. Your "
        "latest steps and the user's recent messages stay as they are. Files, running commands "
        "and other tools are not affected."
    ),
    readonly=True,
    override=True,
    deferred=False,
)


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class _AtRatio:
    at: Annotated[float, Field(gt=0, le=1)]
    fallback_tokens: Annotated[int, Field(ge=1)] | None = None

    def __call__(self, state: ContextState) -> bool:
        if state.ratio is None:
            if self.fallback_tokens is not None:
                return state.input_tokens + state.reserve_tokens >= self.fallback_tokens
            raise ConfigError("Ratio compaction requires a known or configured context window")
        return state.ratio >= self.at


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class _EveryTurns:
    every: Annotated[int, Field(ge=1)]

    def __call__(self, state: ContextState) -> bool:
        return state.turns_since_compaction >= self.every


def at_ratio(
    at: float = _DEFAULT_RATIO, *, fallback_tokens: int | None = None
) -> Callable[[ContextState], bool]:
    return _AtRatio(at, fallback_tokens)


def every_turns(every: int) -> Callable[[ContextState], bool]:
    return _EveryTurns(every)


def _sync_trigger(value: Callable[[ContextState], bool]) -> Callable[[ContextState], bool]:
    if inspect.iscoroutinefunction(value) or inspect.iscoroutinefunction(type(value).__call__):
        raise ConfigError("Compaction triggers must be synchronous")
    return value


type _Trigger = Annotated[Callable[[ContextState], bool], AfterValidator(_sync_trigger)]
_DEFAULT_TRIGGER = _AtRatio(_DEFAULT_RATIO)


class CompactionConfig(CompactionSettings):
    trigger: _Trigger = _DEFAULT_TRIGGER


class Compaction:
    def __init__(
        self,
        *,
        trigger: Callable[[ContextState], bool] = _DEFAULT_TRIGGER,
        model: Model | str | None = None,
        prompt: CompactionPrompt | None = None,
        summarizer: Summarizer | None = None,
        native: bool = False,
        tool: bool = False,
        keep_last_steps: int = 2,
        keep_user_tokens: int = 20_000,
        target_ratio: float | None = None,
        target_tokens: int | None = None,
        max_summary_tokens: int | None = None,
    ) -> None:
        _check_summarizer(summarizer, model=model, prompt=prompt)
        _check_model(model)
        _check_prompt(prompt)
        self.config = CompactionConfig(
            trigger=trigger,
            keep_last_steps=keep_last_steps,
            keep_user_tokens=keep_user_tokens,
            target_ratio=target_ratio,
            target_tokens=target_tokens,
            max_summary_tokens=max_summary_tokens,
        )
        self.summarizer = summarizer
        self.model = model
        self.prompt = prompt
        self.native = native
        self.tool = tool

    def with_model(self, model: Model) -> Self:
        if not isinstance(model, Model):
            raise ConfigError("model must be a Harnessed Model; wrap native models first")
        configured = copy(self)
        configured.model = model
        return configured

    async def install(self, scope: PluginScope) -> None:
        backend = self.model
        if isinstance(backend, str):
            raise ConfigError(
                f"Compaction(model={backend!r}) names a model; Agent(context=...) resolves "
                "names, a mounted Context needs a Model instance"
            )
        if isinstance(backend, AbstractAsyncContextManager):
            await scope.enter(backend)
        scope.provide(
            CompactionPolicy,
            CompactionPolicy(
                self.config,
                self.config.trigger,
                self.summarizer,
                backend,
                self.prompt,
                native=self.native,
            ),
        )


def _check_summarizer(
    summarizer: Summarizer | None, *, model: Model | str | None, prompt: CompactionPrompt | None
) -> None:
    if summarizer is None:
        return
    if not isinstance(summarizer, Summarizer):
        raise ConfigError("summarizer must implement Summarizer; select models with model=")
    if model is not None or prompt is not None:
        raise ConfigError("summarizer is mutually exclusive with model and prompt")


def _check_model(model: Model | str | None) -> None:
    if model is not None and not isinstance(model, str | Model):
        raise ConfigError(
            "model must be a Harnessed Model or name; wrap native models with PydanticAIModel"
        )


def _check_prompt(prompt: CompactionPrompt | None) -> None:
    if prompt is None or callable(prompt):
        return
    if not isinstance(prompt, str) or not prompt.strip():
        raise ConfigError("Compaction prompt must be a non-empty string or factory")


@dataclass(frozen=True, kw_only=True, config=VALUE_CONFIG, slots=True)
class ServerSideCompaction:
    threshold_tokens: Annotated[int, Field(ge=1)]
    fallback: InstanceOf[Compaction] | None = None

    def adapter_for(self, model: Model) -> SupportsServerSideCompaction | None:
        if isinstance(model, SupportsServerSideCompaction) and model.supports_server_compaction:
            return model
        if self.fallback is None:
            raise ConfigError(
                f"ServerSideCompaction is unavailable for {model.info.name!r} with this adapter. "
                "Use a supporting adapter such as OpenAI Responses or set fallback=Compaction()."
            )
        return None


class ContextConfig(PluginConfig):
    max_tokens: Annotated[int, Field(ge=1)] | None = None
    max_tool_output_chars: Annotated[int, Field(ge=256)] = 32_000
    reserve_tokens: Annotated[int, Field(ge=0)] = 0


_DEFAULT_CONTEXT = ContextConfig()


class BudgetedContext[ConfigT: ContextConfig](ContextStrategy[ConfigT], needs=(TokenCounter,)):
    @property
    def max_tokens(self) -> int | None:
        return self.config.max_tokens

    @property
    def max_tool_output_chars(self) -> int:
        return self.config.max_tool_output_chars

    @property
    def reserve_tokens(self) -> int:
        return self.config.reserve_tokens

    async def setup(self, scope: PluginScope) -> None:
        scope.provide(ContextBudget, ContextBudget(self.max_tokens, self.reserve_tokens))
        scope.provide(ToolOutputLimit, ToolOutputLimit(self.max_tool_output_chars))


class Context(BudgetedContext[ContextConfig]):
    keeps_history = True

    def __init__(
        self,
        *,
        max_tokens: int | None = _DEFAULT_CONTEXT.max_tokens,
        max_tool_output_chars: int = _DEFAULT_CONTEXT.max_tool_output_chars,
        compaction: Compaction | ServerSideCompaction | None = None,
        reserve_tokens: int = _DEFAULT_CONTEXT.reserve_tokens,
    ) -> None:
        if compaction is not None and not isinstance(compaction, Compaction | ServerSideCompaction):
            raise ConfigError("compaction must be a Compaction or ServerSideCompaction")
        super().__init__(
            config=ContextConfig(
                max_tokens=max_tokens,
                max_tool_output_chars=max_tool_output_chars,
                reserve_tokens=reserve_tokens,
            )
        )
        self.compaction = compaction

    @property
    def summary_policy(self) -> Compaction | None:
        if isinstance(self.compaction, ServerSideCompaction):
            return self.compaction.fallback
        return self.compaction

    def with_compaction_model(self, model: Model) -> Self:
        summary = self.summary_policy
        if summary is None:
            raise ConfigError("Selecting a summarization model requires a Compaction policy")
        configured = self._configured_copy()
        resolved = summary.with_model(model)
        if isinstance(self.compaction, ServerSideCompaction):
            configured.compaction = replace(self.compaction, fallback=resolved)
        else:
            configured.compaction = resolved
        return configured

    @override
    def create_instance(self) -> Self:
        instance = super().create_instance()
        instance.compaction = self.compaction
        return instance

    async def setup(self, scope: PluginScope) -> None:
        await super().setup(scope)
        self._requested = False
        summary = self.summary_policy
        if summary is not None:
            await summary.install(scope)
        if summary is not None and summary.tool:
            scope[ToolRegistry].register(
                self._request_compaction, spec=_COMPACTION_TOOL, owner=scope
            )

    async def prepare(self, request: ModelRequest, *, model: Model) -> ModelRequest:
        if self._requested:
            self._requested = False
            _, request = await self.scope[CompactionManager].compact(request, model=model)
        server_request = None
        if isinstance(self.compaction, ServerSideCompaction):
            adapter = self.compaction.adapter_for(model)
            if adapter is not None:
                server_request = adapter.prepare_server_compaction(
                    request, threshold_tokens=self.compaction.threshold_tokens
                )
                if self.compaction.fallback is None:
                    return server_request
        return await self.scope[CompactionManager].prepare(
            request, model=model, server_request=server_request
        )

    async def recover(self, request: ModelRequest, *, model: Model) -> bool:
        if self.summary_policy is None:
            return False
        return await self.scope[CompactionManager].recover(request, model=model)

    async def compact(
        self, request: ModelRequest, *, model: Model
    ) -> CompactionAppliedEvent | None:
        if isinstance(self.compaction, ServerSideCompaction) and self.compaction.fallback is None:
            return None
        applied, _ = await self.scope[CompactionManager].compact(request, model=model)
        return applied

    def _request_compaction(self) -> str:
        self._requested = True
        return "The earlier conversation is summarized before your next step."

    @hook(SessionOpened)
    def _validate_server_compaction(self, _event: SessionOpened) -> None:
        if isinstance(self.compaction, ServerSideCompaction):
            self.compaction.adapter_for(self.scope[Model])
