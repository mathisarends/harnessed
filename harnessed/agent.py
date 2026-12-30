from collections.abc import AsyncGenerator, Iterable
from contextlib import asynccontextmanager
from typing import Any, Unpack, overload

from .approvals import Approvals
from .children import ChildSessionRequest
from .context import Context, ContextStrategy, TokenEstimates
from .errors import ConfigError, DeclarationError
from .models import Model, UserMessage
from .models.pydantic_ai import PydanticAIModel
from .output.result import RunResult
from .plugin import Plugin, Service
from .prompts import SystemPrompt
from .prompts.values import PromptComposition
from .runtime.composition import CompositionDescription, PluginValidation
from .runtime.definition import AgentDefinition, PluginEntry, SessionOpening
from .runtime.limits import Limits
from .runtime.loop import Loop
from .runtime.options import RunOptions
from .runtime.prompt import PromptRenderer
from .runtime.react_loop import ReActLoop
from .runtime.session import Session
from .runtime.skill_tools import SkillTools
from .sessions import SessionState, SessionStore


class Agent:
    def __init__(
        self,
        *,
        model: Model | str | None = None,
        instructions: str | SystemPrompt | None = None,
        approvals: Approvals | None = None,
        context: ContextStrategy | None = None,
        limits: Limits | None = None,
        plugins: Iterable[PluginEntry] = (),
        loop: Loop | None = None,
        plugin_validation: PluginValidation = PluginValidation.ERROR,
    ) -> None:
        self.loop = _validated_loop(loop)
        self.model = _resolve_model(model)
        self.context = _validated_context(context)
        self.limits = _validated_limits(limits)
        self.approvals = _validated_approvals(approvals)
        self.instructions = _validated_instructions(instructions)
        self._definition = AgentDefinition(
            (*self._core_plugins(), *plugins), plugin_validation=plugin_validation
        )

    @property
    def plugins(self) -> tuple[Plugin, ...]:
        return self._definition.plugins

    @property
    def prompt(self) -> PromptComposition:
        return self._definition.prompt

    @property
    def plugin_validation(self) -> PluginValidation:
        return self._definition.plugin_validation

    def describe(self) -> CompositionDescription:
        return self._definition.description

    def _core_plugins(self) -> list[Plugin]:
        core: list[Plugin] = []
        if self.model is not None:
            core.append(Service(Model, self.model))
        core.extend(
            (
                TokenEstimates(),
                _with_resolved_models(self.context),
                PromptRenderer(self.instructions),
            )
        )
        core.extend((self.approvals, self.loop, SkillTools()))
        if self.limits is not None:
            core.append(self.limits)
        return core

    @asynccontextmanager
    async def session(
        self,
        *,
        state: SessionState | None = None,
        id: str | None = None,
        store: SessionStore | None = None,
        commit_timeout_seconds: float | None = None,
        restore_outputs: Iterable[type[Any]] = (),
    ) -> AsyncGenerator[Session]:
        opening = SessionOpening(
            state=state,
            id=id,
            store=store,
            commit_timeout_seconds=commit_timeout_seconds,
            restore_outputs=restore_outputs,
        )
        async with self._definition.session(opening) as session:
            yield session

    @asynccontextmanager
    async def child_session(self, request: ChildSessionRequest) -> AsyncGenerator[Session]:
        opening = SessionOpening(
            id=request.session_id,
            state=request.state,
            store=request.store,
            commit_timeout_seconds=request.commit_timeout_seconds,
            child=request,
        )
        async with self._definition.session(opening) as session:
            yield session

    @overload
    async def run[T](
        self,
        content: str | UserMessage,
        *,
        state: SessionState | None = None,
        output: type[T],
        **options: Unpack[RunOptions],
    ) -> RunResult[T]: ...

    @overload
    async def run(
        self,
        content: str | UserMessage,
        *,
        state: SessionState | None = None,
        output: None = None,
        **options: Unpack[RunOptions],
    ) -> RunResult[None]: ...

    async def run(
        self,
        content: str | UserMessage,
        *,
        state: SessionState | None = None,
        output: type[Any] | None = None,
        **options: Unpack[RunOptions],
    ) -> RunResult[Any]:
        async with self.session(state=state) as session:
            return await session.run(content, output=output, **options)


def _validated_loop(loop: Loop | None) -> Loop:
    if loop is None:
        return ReActLoop()
    if not isinstance(loop, Loop):
        raise ConfigError("loop must be a Loop such as ReActLoop")
    return loop


def _validated_context(context: ContextStrategy | None) -> ContextStrategy:
    if context is None:
        return Context()
    if not isinstance(context, ContextStrategy):
        raise ConfigError("context must be a ContextStrategy such as Context")
    return context


def _validated_limits(limits: Limits | None) -> Limits | None:
    if limits is not None and not isinstance(limits, Limits):
        raise ConfigError("limits must be a Limits policy")
    return limits


def _validated_approvals(approvals: Approvals | None) -> Approvals:
    if approvals is None:
        return Approvals()
    if not isinstance(approvals, Approvals):
        raise ConfigError("approvals must be an Approvals policy")
    return approvals


def _validated_instructions(
    instructions: str | SystemPrompt | None,
) -> str | SystemPrompt | None:
    if instructions is not None and not isinstance(instructions, str | SystemPrompt):
        raise DeclarationError("instructions must be text or a SystemPrompt")
    return instructions


def _resolve_model(value: Model | str | None) -> Model | None:
    if isinstance(value, str):
        return PydanticAIModel(value)
    if value is None or isinstance(value, Model):
        return value
    raise ConfigError(
        "model must implement harnessed.models.Model; wrap native models with PydanticAIModel"
    )


def _with_resolved_models(context: ContextStrategy) -> ContextStrategy:
    if not isinstance(context, Context):
        return context
    compaction = context.summary_policy
    if compaction is None or not isinstance(compaction.model, str):
        return context
    model = PydanticAIModel(compaction.model)
    return context.with_compaction_model(model)
