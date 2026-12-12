from typing import Literal, assert_type

from pydantic import BaseModel

from examples.plugin_authoring.training import Training
from examples.plugin_authoring.training.events import ProgressEvent, TrainingEventKind
from harnessed import Agent as AppAgent
from harnessed import Limits, OutputContract, Plugin, StepLimit, ToolContext, Turns, tool
from harnessed.errors import PluginDependencyError
from harnessed.events import (
    Compaction,
    CompactionOutcome,
    IncludedObservation,
    Message,
    Model,
    ModelAttemptOutcome,
    ModelRequestOutcome,
    Observation,
    RetryKind,
    Text,
    Tool,
    Turn,
    TurnOutcome,
)
from harnessed.events.stream import StreamItem, TurnResultEvent
from harnessed.kernel import (
    Inject,
    MountInfo,
    PluginDependencyIssue,
    PluginSpec,
    PluginState,
    Scope,
    hook,
    needs,
)
from harnessed.models import (
    AssistantMessage,
    ModelRequest,
    ModelResponse,
    ToolArgumentsMode,
    ToolCallDelta,
    ToolCallStart,
    ToolDefinition,
    ToolMessage,
    UserMessage,
)
from harnessed.output.result import RunResult
from harnessed.plugins import BudgetHints, Introspection, Rules, ToolOutputPreview
from harnessed.plugins.introspection import (
    PluginDetails,
    PluginList,
    ServiceList,
    ToolReport,
    UnknownMount,
)
from harnessed.runtime.composition import PluginValidation
from harnessed.runtime.handles import RunHandle, RunStream
from harnessed.runtime.session import Session
from harnessed.sessions import InspectionSnapshot, SessionInspection, ToolDiagnostic
from harnessed.sessions.log import SessionLog
from harnessed.tools import SessionTools, ToolAvailability, ToolExplanation


class EventObserver(Plugin):
    log = needs(SessionLog)

    @hook(Training.ProgressEvent)
    def on_progress(self, event: Training.ProgressEvent) -> None:
        assert_type(event, ProgressEvent)
        assert_type(event.type, Literal[TrainingEventKind.PROGRESS])
        assert_type(event.percent, float)

    @hook(Compaction.AppliedEvent)
    def on_compaction(self, event: Compaction.AppliedEvent) -> None:
        assert_type(event.freed_tokens, int)

    @hook(Model.RetryScheduledEvent)
    def on_retry(self, event: Model.RetryScheduledEvent) -> None:
        assert_type(event.delay_seconds, float | None)

    @hook(Message.AssistantEvent)
    async def on_assistant(self, event: Message.AssistantEvent) -> None:
        assert_type(event.message, AssistantMessage)
        assert_type(event.interrupted, bool)
        assert_type(event.request_id, str)
        assert_type(self.log.request(event.request_id), ModelRequest | None)

    @hook(Model.RequestFailedEvent)
    async def on_model_failure(self, event: Model.RequestFailedEvent) -> None:
        assert_type(event.outcome, ModelRequestOutcome)

    @hook(Observation.IncludedEvent)
    async def on_included(self, event: Observation.IncludedEvent) -> None:
        assert_type(event.observations, tuple[IncludedObservation, ...])
        assert_type(event.observations[0].turn_id, str)
        assert_type(event.observations[0].step, int)
        assert_type(event.observations[0].message_id, str)
        assert_type(event.observations[0].refs, tuple[str, ...])

    @hook(Tool.ExecutionFinishedEvent)
    async def on_tool_finished(self, event: Tool.ExecutionFinishedEvent) -> None:
        assert_type(event.call_id, str)

    @hook(Turn.EndedEvent)
    async def on_turn(self, event: Turn.EndedEvent) -> None:
        assert_type(event.reason, TurnOutcome)


class CountingTools(Plugin, needs=(str,)):
    counts = PluginState[dict[str, int]](dict)

    def can_count(self, *, injected: Inject[str]) -> bool:
        assert_type(injected, str)
        return bool(injected)

    @tool(
        when=can_count,
        readonly=True,
        output_limit=None,
        description="Count a value for the selected service.",
    )
    async def count(self, value: int, *, injected: Inject[str]) -> int:
        assert_type(injected, str)
        assert_type(self.counts, dict[str, int])
        assert_type(type(self).counts, PluginState[dict[str, int]])
        self.counts[injected] = value
        return value


async def consumer(agent: Session) -> None:
    assert_type(await agent.append_message(UserMessage("Include source URLs.")), None)
    assert_type(CountingTools().create_instance(), CountingTools)
    assert_type(await CountingTools().count(1, injected="service"), int)
    assert_type(await agent.run("hello"), RunResult[None])


def invalid_tool_description() -> None:
    tool(description=42)  # ty: ignore[invalid-argument-type]


def tool_condition_signatures() -> None:
    def ready(*, service: Inject[str]) -> bool:
        return bool(service)

    async def async_ready() -> bool:
        return True

    tool(when=ready)
    tool(when=None)
    tool(when=True)  # ty: ignore[invalid-argument-type]
    tool(when="yes")  # ty: ignore[invalid-argument-type]
    tool(when=async_ready)  # ty: ignore[invalid-argument-type]


class Triage(BaseModel):
    severity: int


class TriagePlugin(Plugin):
    turns = needs(Turns)

    async def queue_triage(self, contract: OutputContract[Triage]) -> None:
        assert_type(await self.turns.submit("Review"), RunHandle[None])
        assert_type(await self.turns.submit("Review", output=Triage), RunHandle[Triage])
        assert_type(await self.turns.submit("Review", output=contract), RunHandle[Triage])


async def structured_consumer(agent: AppAgent, session: Session) -> None:
    result = await session.run("Triage", output=Triage)
    assert_type(result, RunResult[Triage])
    assert_type(result.output.severity, int)
    assert_type(result.require_output(), Triage)
    assert_type(await agent.run("Triage", output=Triage), RunResult[Triage])
    assert_type(await agent.run(UserMessage("Triage"), output=Triage), RunResult[Triage])
    handle = await session.submit("Triage", output=Triage)
    assert_type(handle, RunHandle[Triage])
    assert_type(await handle.result(), RunResult[Triage])
    assert_type((await handle.result()).output.severity, int)
    assert_type(await handle.cancel(), None)
    contract = OutputContract("triage.v1", Triage)
    assert_type(await session.run("Triage", output=contract), RunResult[Triage])
    assert_type(await session.submit("Triage", output=contract), RunHandle[Triage])
    _ = result.output.missing  # ty: ignore[missing-attribute]
    await session.run("Triage", output="wrong type")  # ty: ignore[no-matching-overload]


async def submitted_handles_do_not_stream(session: Session) -> None:
    handle = await session.submit("Work")
    assert_type(handle, RunHandle[None])
    assert_type(handle.id, str)
    assert_type(handle.done(), bool)
    assert_type(await handle.result(), RunResult[None])
    async for _ in handle:  # ty: ignore[not-iterable]
        pass
    await handle.aclose()  # ty: ignore[missing-attribute]


async def unstructured_stream(session: Session) -> None:
    async with session.stream("Work") as stream:
        assert_type(stream, RunStream[None])
        assert_type(stream.id, str)
        assert_type(stream.done(), bool)
        assert_type(await stream.result(), RunResult[None])
        assert_type(await stream.cancel(), None)
        assert_type(await stream.aclose(), None)
        async for event in stream:
            assert_type(event, StreamItem[None])
            match event:
                case Text.DeltaEvent(text=text):
                    assert_type(text, str)
                case Training.ProgressEvent(percent=percent):
                    assert_type(percent, float)
                    assert_type(Training.ProgressEvent(percent=percent), ProgressEvent)
                case Rules.RuleTriggeredEvent(rule=rule):
                    assert_type(rule, str)
                case ToolOutputPreview.SpillCreatedEvent(tokens=tokens):
                    assert_type(tokens, int)


async def typed_introspection(session: Session, mount_id: str) -> None:
    inspector = session.plugin(Introspection)
    assert_type(await inspector.list_plugins(), PluginList)
    assert_type(await inspector.inspect_plugin(mount_id), PluginDetails | UnknownMount)
    assert_type(await inspector.list_services(), ServiceList)
    assert_type(await inspector.explain_tool("work"), ToolReport)


async def typed_stream(session: Session) -> None:
    async def wait_for_output(handle: RunHandle[Triage]) -> RunResult[Triage]:
        return await handle.result()

    assert_type(session.tools, SessionTools)
    assert_type(session.tools.names, frozenset[str])
    assert_type(session.inspection, SessionInspection)
    state = session.inspection.snapshot()
    assert_type(state, InspectionSnapshot)
    assert_type(state.mount("id"), MountInfo | None)
    assert_type(state.dependencies("id"), tuple[MountInfo, ...])
    assert_type(session.inspection.explain_tool("work"), ToolDiagnostic)
    async with session.stream("Triage", output=OutputContract("triage.v1", Triage)) as run_stream:
        assert_type(run_stream, RunStream[Triage])
        assert_type(await wait_for_output(run_stream), RunResult[Triage])
        assert_type(await run_stream.result(), RunResult[Triage])
        async for event in run_stream:
            assert_type(event, StreamItem[Triage])
            if isinstance(event, TurnResultEvent):
                assert_type(event, TurnResultEvent[Triage])
                assert_type(event.result, RunResult[Triage])
                assert_type(event.result.output.severity, int)
            elif isinstance(event, Tool.CallGenerationStartedEvent):
                assert_type(event.call, ToolCallStart)
            elif isinstance(event, Tool.ExecutionStartedEvent):
                assert_type(event.call_id, str)
            elif isinstance(event, Tool.ArgumentsDeltaEvent):
                assert_type(event.delta, ToolCallDelta)
                assert_type(event.delta.mode, ToolArgumentsMode)
            elif isinstance(event, Compaction.FinishedEvent):
                assert_type(event.compaction_id, str)
                assert_type(event.outcome, CompactionOutcome)
            elif isinstance(event, Model.AttemptStartedEvent):
                assert_type(event.attempt, int | None)
                assert_type(event.retry_count, int | None)
                assert_type(event.retry_kind, RetryKind)
            elif isinstance(event, Model.AttemptFinishedEvent):
                assert_type(event.outcome, ModelAttemptOutcome)

    async with session.stream("Triage", output=Triage) as stream:
        assert_type(stream, RunStream[Triage])
        assert_type(await stream.result(), RunResult[Triage])


async def functional_scope(scope: Scope) -> None:
    # The standalone kernel Scope stays independent of agent tools.
    assert_type(scope.extend(), Scope)


async def tool_scope(scope: Scope) -> None:
    class Echo(Plugin):
        @tool(readonly=True)
        async def echo(self, value: str, *, call: Inject[ToolContext]) -> str:
            assert_type(call.cancelled, bool)
            return value

    assert_type(await Echo().echo("value", call=ToolContext.__new__(ToolContext)), str)
    assert_type(scope.extend(), Scope)


def invalid_message_shapes() -> None:
    UserMessage("hello", tool_calls=())  # ty: ignore[unknown-argument]
    AssistantMessage("answer", tool_call_id="wrong role")  # ty: ignore[unknown-argument]
    ToolMessage("missing call ID")  # ty: ignore[missing-argument]
    ModelResponse(UserMessage("wrong model response role"))  # ty: ignore[invalid-argument-type]


def plugin_configuration_signatures() -> None:
    limits = Limits(max_steps=50, token_budget=100_000)
    bounded = AppAgent(limits=limits, plugins=[BudgetHints()])
    assert_type(bounded.limits, Limits | None)
    assert_type(limits.config.token_budget, int | None)
    agent = AppAgent(plugin_validation=PluginValidation.WARN)
    assert_type(agent.plugin_validation, PluginValidation)
    AppAgent(plugin_validation="ignore")  # ty: ignore[invalid-argument-type]
    loop = StepLimit(max_steps=8)
    assert_type(loop.config.max_steps, int)
    assert_type(ToolOutputPreview(max_files=4).config.max_files, int)
    StepLimit(max_steps="8")  # ty: ignore[invalid-argument-type]
    StepLimit(max_steps=8, max_step=8)  # ty: ignore[unknown-argument]


def dependency_diagnostics(scope: Scope, error: PluginDependencyError) -> None:
    assert_type(scope.plugin_diagnostics(), tuple[PluginDependencyIssue, ...])
    assert_type(error.issues, tuple[PluginDependencyIssue, ...])
    assert_type(error.issues[0].plugin, PluginSpec)


def tool_diagnostics(tools: SessionTools) -> None:
    assert_type(tools.explain(CountingTools.count), ToolExplanation)
    explanation = tools.explain("lookup")
    assert_type(explanation, ToolExplanation)
    assert_type(explanation.availability, ToolAvailability)
    assert_type(explanation.definition, ToolDefinition | None)


async def state_consumer(agent: AppAgent) -> None:
    from harnessed.sessions import SessionState

    result = await agent.run("first")
    assert_type(result.state, SessionState)
    assert_type(result.state.to_json(), str)
    async with agent.session(state=SessionState.from_json(result.state.to_json())) as session:
        assert_type(session.state(), SessionState)
        imported = SessionState.from_messages(session.messages, assets=())
        assert_type(imported, SessionState)


async def message_input_contract(session: Session, agent: AppAgent) -> None:
    request = ModelRequest((UserMessage("Task"),))
    assert_type(request.append_message(UserMessage("Additional knowledge")), ModelRequest)
    assert_type(await session.append_message(UserMessage("Recorded fact")), None)
    assert_type(session.observe(UserMessage("Screen"), source="browser", refs=("frame",)), None)
    assert_type(await agent.run("Task"), RunResult[None])
    assert_type(await session.run(UserMessage("Task")), RunResult[None])
    session.observe("Screen", source="browser")  # ty: ignore[invalid-argument-type]
    await session.append_message("Fact")  # ty: ignore[invalid-argument-type]
