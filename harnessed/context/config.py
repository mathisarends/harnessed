import inspect
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from copy import copy
from dataclasses import replace
from typing import Annotated, Self, override

from pydantic import AfterValidator, Field, InstanceOf
from pydantic.dataclasses import dataclass

from harnessed.errors import ConfigError
from harnessed.events import Compaction as CompactionEvents
from harnessed.kernel import PluginScope, hook
from harnessed.models import Model, ModelRequest, SupportsServerSideCompaction
from harnessed.models.values import VALUE_CONFIG
from harnessed.plugin import PluginConfig
from harnessed.sessions.hooks import SessionOpened

from .budget import ContextBudget
from .compaction import (
    CompactionManager,
    CompactionPolicy,
    CompactionPrompt,
    CompactionSettings,
    Summarizer,
)
from .meter import ContextState
from .strategy import ContextStrategy
from .tokens import TokenCounter
from .tool_output_limit import ToolOutputLimit

_DEFAULT_RATIO = 0.8


@dataclass(frozen=True, config=VALUE_CONFIG)
class _AtRatio:
    at: Annotated[float, Field(gt=0, le=1)]
    fallback_tokens: Annotated[int, Field(ge=1)] | None = None

    def __call__(self, state: ContextState) -> bool:
        if state.ratio is None:
            if self.fallback_tokens is not None:
                return state.input_tokens + state.reserve_tokens >= self.fallback_tokens
            raise ConfigError("Ratio compaction requires a known or configured context window")
        return state.ratio >= self.at


@dataclass(frozen=True, config=VALUE_CONFIG)
class _EveryTurns:
    every: Annotated[int, Field(ge=1)]

    def __call__(self, state: ContextState) -> bool:
        return state.turns_since_compaction >= self.every


def at_ratio(at: float = _DEFAULT_RATIO) -> Callable[[ContextState], bool]:
    """Compact when input plus reserved output reaches this window ratio."""
    return _AtRatio(at)


def every_turns(every: int) -> Callable[[ContextState], bool]:
    """Compact after this many newly completed turns."""
    return _EveryTurns(every)


def _sync_trigger(value: Callable[[ContextState], bool]) -> Callable[[ContextState], bool]:
    if inspect.iscoroutinefunction(value) or inspect.iscoroutinefunction(type(value).__call__):
        raise ValueError("Compaction triggers must be synchronous")
    return value


def _select_trigger(
    trigger: Callable[[ContextState], bool] | None,
    at: float | None,
    fallback_tokens: int | None,
) -> Callable[[ContextState], bool]:
    if trigger is None:
        return _AtRatio(_DEFAULT_RATIO if at is None else at, fallback_tokens)
    if at is not None or fallback_tokens is not None:
        raise ConfigError("Choose a custom trigger or a ratio")
    return trigger


type _Trigger = Annotated[Callable[[ContextState], bool], AfterValidator(_sync_trigger)]
_DEFAULT_TRIGGER = _AtRatio(_DEFAULT_RATIO)


class CompactionConfig(CompactionSettings):
    trigger: _Trigger = _DEFAULT_TRIGGER


class Compaction:
    """Summarize older history and retain complete steps across turn boundaries.

    Trigger ratios include reserved output; target ratios measure input only.
    Targets are best effort. max_summary_tokens is a strict text ceiling.
    prompt replaces the complete system prompt; llm selects its language model.
    A custom summarizer owns both and cannot be combined with either option.
    """

    def __init__(
        self,
        *,
        trigger: Callable[[ContextState], bool] | None = None,
        at: float | None = None,
        fallback_tokens: int | None = None,
        llm: Model | str | None = None,
        prompt: CompactionPrompt | None = None,
        summarizer: Summarizer | None = None,
        keep_last_steps: int = 2,
        target_ratio: float | None = None,
        target_tokens: int | None = None,
        max_summary_tokens: int | None = None,
    ) -> None:
        if summarizer is not None:
            if not isinstance(summarizer, Summarizer):
                raise ConfigError("summarizer must implement Summarizer; select models with llm=")
            if llm is not None or prompt is not None:
                raise ConfigError("summarizer is mutually exclusive with llm and prompt")
        if llm is not None and not isinstance(llm, str | Model):
            raise ConfigError(
                "llm must be a Harnessed Model or name; wrap native models with PydanticAIModel"
            )
        if (
            prompt is not None
            and not callable(prompt)
            and (not isinstance(prompt, str) or not prompt.strip())
        ):
            raise ConfigError("Compaction prompt must be a non-empty string or factory")
        self.config = CompactionConfig(
            trigger=_select_trigger(trigger, at, fallback_tokens),
            keep_last_steps=keep_last_steps,
            target_ratio=target_ratio,
            target_tokens=target_tokens,
            max_summary_tokens=max_summary_tokens,
        )
        self.summarizer = summarizer
        self.llm = llm
        self.prompt = prompt

    def with_llm(self, llm: Model) -> Self:
        """Return a copy that summarizes with this model instead of the configured one."""
        if not isinstance(llm, Model):
            raise ConfigError("llm must be a Harnessed Model; wrap native models first")
        configured = copy(self)
        configured.llm = llm
        return configured

    async def install(self, scope: PluginScope) -> None:
        """Publish the compaction policy, entering a summarization model that needs it."""
        backend = self.llm
        if isinstance(backend, str):
            raise ConfigError(
                f"Compaction(llm={backend!r}) names a model; Agent(context=...) resolves "
                "names, a mounted Context needs a Model instance"
            )
        if isinstance(backend, AbstractAsyncContextManager):
            await scope.enter(backend)
        scope.provide(
            CompactionPolicy,
            CompactionPolicy(
                self.config, self.config.trigger, self.summarizer, backend, self.prompt
            ),
        )


@dataclass(frozen=True, kw_only=True, config=VALUE_CONFIG)
class ServerSideCompaction:
    """Require compaction during generation unless a local fallback is supplied.

    An explicit fallback also handles local budget pressure, overflow and manual compaction.
    """

    threshold_tokens: Annotated[int, Field(ge=1)]
    fallback: InstanceOf[Compaction] | None = None

    def adapter_for(self, model: Model) -> SupportsServerSideCompaction | None:
        """Check the selected model at startup and again after any model change."""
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
    """Share the request and tool limits across the built-in context strategies."""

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
    """Bound model input and individual tool results. Summarize history when configured.

    Budgets are measured with the session's ``TokenCounter``, which ``TokenEstimates``
    provides.
    """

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
        """The local summary recipe, whether selected directly or as a fallback."""
        if isinstance(self.compaction, ServerSideCompaction):
            return self.compaction.fallback
        return self.compaction

    def with_compaction_model(self, model: Model) -> Self:
        """Copy this recipe with a resolved model for its existing compaction policy."""
        summary = self.summary_policy
        if summary is None:
            raise ConfigError("Selecting a summarization model requires a Compaction policy")
        configured = self._configured_copy()
        resolved = summary.with_llm(model)
        if isinstance(self.compaction, ServerSideCompaction):
            configured.compaction = replace(self.compaction, fallback=resolved)
        else:
            configured.compaction = resolved
        return configured

    @override
    def create_instance(self) -> Self:
        instance = super().create_instance()
        # A resolved model belongs to the recipe and is shared across activations.
        instance.compaction = self.compaction
        return instance

    async def setup(self, scope: PluginScope) -> None:
        await super().setup(scope)
        summary = self.summary_policy
        if summary is not None:
            await summary.install(scope)

    async def prepare(self, request: ModelRequest, *, model: Model) -> ModelRequest:
        """Check the model captured for this step, including temporary replacements."""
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
        """Summarize history after an overflow; only a configured ``Compaction`` does so."""
        if self.summary_policy is None:
            return False
        return await self.scope[CompactionManager].recover(request, model=model)

    async def compact(
        self, request: ModelRequest, *, model: Model
    ) -> CompactionEvents.AppliedEvent | None:
        """Summarize completed history now, with the configured ``Compaction`` settings if any."""
        if isinstance(self.compaction, ServerSideCompaction) and self.compaction.fallback is None:
            return None
        applied, _ = await self.scope[CompactionManager].compact(request, model=model)
        return applied

    @hook(SessionOpened)
    def _validate_server_compaction(self, _event: SessionOpened) -> None:
        # A plugin may supply the model after Context mounts, so check the settled composition.
        if isinstance(self.compaction, ServerSideCompaction):
            self.compaction.adapter_for(self.scope[Model])
