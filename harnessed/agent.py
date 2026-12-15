from collections.abc import AsyncGenerator, Iterable
from contextlib import asynccontextmanager
from typing import Any, Unpack, overload

from harnessed.approvals import Approvals
from harnessed.children import ChildSessionRequest
from harnessed.context import Context, ContextStrategy, TokenEstimates
from harnessed.errors import ConfigError
from harnessed.models import Model, UserMessage
from harnessed.models.pydantic_ai import PydanticAIModel
from harnessed.output import OutputContract
from harnessed.output.result import RunResult
from harnessed.plugin import Plugin, Service
from harnessed.prompts import SystemPrompt
from harnessed.prompts.instructions import PromptRenderer
from harnessed.prompts.values import PromptComposition
from harnessed.runtime.composition import CompositionDescription, PluginValidation
from harnessed.runtime.definition import AgentDefinition, PluginEntry, SessionOpening
from harnessed.runtime.limits import Limits
from harnessed.runtime.loop import Loop
from harnessed.runtime.options import RunOptions
from harnessed.runtime.react_loop import ReActLoop
from harnessed.runtime.session import Session
from harnessed.sessions import SessionRecovery, SessionState, SessionStore
from harnessed.skills.tools import SkillTools


class Agent:
    """A reusable definition that opens independent sessions.

    Each argument places one plugin: ``model`` fills the ``model`` slot,
    ``instructions`` the ``prompt`` slot, and ``approvals``, ``context``, optional ``limits`` and
    ``loop`` their own. An agent also lists ``TokenEstimates()`` for the token
    counter and ``SkillTools()`` in the ``skill_tools`` slot. All of them mount
    before ``plugins``, and model names are resolved through PydanticAI.
    ``agent.plugins`` and ``agent.describe()`` show the resulting list.

    Every session mounts its own plugin activations. The application owns what
    several sessions share, such as a connection pool, and lists it as a
    ``Service`` in each agent that needs it.
    """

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
        if loop is None:
            loop = ReActLoop()
        if not isinstance(loop, Loop):
            raise ConfigError("loop must be a Loop such as ReActLoop")
        self.loop = loop
        self.model = _resolve_model(model)
        if context is None:
            context = Context()
        if not isinstance(context, ContextStrategy):
            raise ConfigError("context must be a ContextStrategy such as Context")
        self.context = context
        if limits is not None and not isinstance(limits, Limits):
            raise ConfigError("limits must be a Limits policy")
        self.limits = limits
        self.approvals = Approvals() if approvals is None else approvals
        if not isinstance(self.approvals, Approvals):
            raise ConfigError("approvals must be an Approvals policy")
        if instructions is not None and not isinstance(instructions, str | SystemPrompt):
            raise TypeError("instructions must be text or a SystemPrompt")
        self.instructions = instructions
        core: list[Plugin] = []
        if self.model is not None:
            core.append(Service(Model, self.model))
        # The counter precedes the context policy that needs it, which keeps the mount order.
        core.extend(
            (TokenEstimates(), _with_resolved_models(self.context), PromptRenderer(instructions))
        )
        core.extend((self.approvals, loop, SkillTools()))
        if limits is not None:
            core.append(limits)
        self._definition = AgentDefinition((*core, *plugins), plugin_validation=plugin_validation)

    @property
    def plugins(self) -> tuple[Plugin, ...]:
        """Every plugin a session mounts, in mount order."""
        return self._definition.plugins

    @property
    def prompt(self) -> PromptComposition:
        """The application's instructions followed by those of the plugins."""
        return self._definition.prompt

    @property
    def plugin_validation(self) -> PluginValidation:
        return self._definition.plugin_validation

    def describe(self) -> CompositionDescription:
        """Inspect the configured plugins and their service declarations without mounting."""
        return self._definition.description

    @asynccontextmanager
    async def session(
        self,
        *,
        state: SessionState | SessionRecovery | None = None,
        id: str | None = None,
        store: SessionStore | None = None,
        commit_timeout_seconds: float | None = None,
        restore_outputs: Iterable[type[Any] | OutputContract[Any]] = (),
    ) -> AsyncGenerator[Session]:
        """Open a live conversation, optionally continuing an application-owned value.

        With a ``store``, the session persists itself: opening with an ``id``
        reopens what the store holds for it, or starts the session fresh, and
        every ``SessionCommit`` of this session and of its child sessions is
        written at durability barriers. Harnessed does not store conversations
        itself. A store's ``write`` must not write to or flush its own session.
        ``commit_timeout_seconds`` bounds each write; an expired one fails the
        commit with ``CommitTimeout``. Child sessions share the deadline.

        ``state`` continues an in-memory value instead: a terminal
        ``SessionState``, or a ``SessionRecovery`` whose journal may contain an
        open turn. Interrupted activity is repaired on open. With a store, only
        a ``SessionState`` for a session the store does not hold is accepted.
        """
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
        """Open the isolated child conversation for its initial run or a follow-up."""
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
        output: type[T] | OutputContract[T],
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
        output: type[Any] | OutputContract[Any] | None = None,
        **options: Unpack[RunOptions],
    ) -> RunResult[Any]:
        """Run one task in a new session."""
        async with self.session(state=state) as session:
            return await session.run(content, output=output, **options)


def _resolve_model(value: Model | str | None) -> Model | None:
    if isinstance(value, str):
        return PydanticAIModel(value)
    if value is None or isinstance(value, Model):
        return value
    raise ConfigError(
        "model must implement harnessed.models.Model; wrap native models with PydanticAIModel"
    )


def _with_resolved_models(context: ContextStrategy) -> ContextStrategy:
    """Replace a summarization model name with its model; other settings are kept."""
    if not isinstance(context, Context):
        return context
    compaction = context.summary_policy
    if compaction is None or not isinstance(compaction.llm, str):
        return context
    model = PydanticAIModel(compaction.llm)
    return context.with_compaction_model(model)
