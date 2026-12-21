import asyncio
import json
from contextlib import AsyncExitStack
from dataclasses import replace

import pytest

from harnessed import (
    Agent,
    ApprovalRules,
    Approvals,
    Decision,
    Inject,
    Plugin,
    PluginScope,
    ReActLoop,
    ToolContext,
    hook,
    needs,
    tool,
)
from harnessed.approvals import ApprovalReviewRequest
from harnessed.events import (
    ApprovalNeededEvent,
    ApprovalRequestedEvent,
    ApprovalResolvedEvent,
    ApprovalStatus,
    ControlState,
    SessionControlChangedEvent,
    SubagentApprovalRequestedEvent,
    SubagentFinishedEvent,
    SubagentLinkedEvent,
    SubagentStartedEvent,
    SubagentStatus,
    ToolProgressEvent,
)
from harnessed.hooks import SessionOpened
from harnessed.models import (
    ApprovalResponse,
    ApprovalSource,
    AssistantMessage,
    ImageReference,
    ModelChunk,
    ModelUsage,
    ProviderState,
    ToolCall,
    ToolMessage,
    ToolStatus,
    UserMessage,
)
from harnessed.plugins import Subagents
from harnessed.sessions import SessionState
from harnessed.sessions.log import SessionLog
from harnessed.testing import CallbackModel, ScriptedModel
from tests._audit import Audit, AuditProjection, roundtrip
from tests._commits import CommitRecorder
from tests._skills import own_tools


def delegate(agent="review", task="Review this task", *, id=None):
    options = {} if id is None else {"id": id}
    return ToolCall("delegate", {"agent": agent, "task": task}, **options)


def coordinator(child, calls=None, **limits):
    model = ScriptedModel(
        [[ModelChunk(tool_call=call) for call in (calls or [delegate()])], "Parent answer"]
    )
    return Agent(
        model=model,
        instructions="Private parent instructions",
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"review": child}, **limits)],
    )


class Progress(Plugin):
    @tool(readonly=True)
    async def inspect(self, *, context: Inject[ToolContext]) -> str:
        await context.progress("Inspecting")
        return "Inspected"


async def test_child_sessions_share_the_parent_commit_deadline():
    deadlines: list[float | None] = []

    class Deadline(Plugin, needs=(SessionLog,)):
        log = needs(SessionLog)

        @hook(SessionOpened)
        def opened(self, event: SessionOpened) -> None:
            deadlines.append(self.log.commit_timeout_seconds)

    child = Agent(model=ScriptedModel(["Child answer"]), plugins=[Deadline()])
    parent = coordinator(child)
    store = CommitRecorder()
    async with parent.session(store=store, commit_timeout_seconds=30.0) as session:
        await session.run("Delegate")
        child_id = session.children[0].id
    assert deadlines == [30.0]
    assert child_id in store


async def test_isolated_sessions_progress_receipts_and_usage():
    child_model = ScriptedModel(
        [
            [ModelChunk(tool_call=ToolCall("inspect")), ModelChunk(usage=ModelUsage(3, 2))],
            [ModelChunk(text="Child answer", usage=ModelUsage(4, 1))],
        ]
    )
    store = CommitRecorder()
    child = Agent(model=child_model, instructions="Specialist instructions", plugins=[Progress()])
    parent = coordinator(child)
    async with parent.session(store=store) as session:
        await session.append_message(UserMessage("Private additive parent context"))
        result = await session.run("Secret parent prompt")
        parent_id = session.id
        snapshot = session.children[0]
        assert snapshot.status is SubagentStatus.COMPLETED
        assert snapshot.text == "Child answer"
        assert snapshot.usage.total_tokens == 10
        assert session.usage.total_tokens == 0
        assert session.tree_usage.total_tokens == 10
        assert session.parent is None
        assert result.text == "Parent answer"
        receipt = json.loads(result.tool_calls[0][1].text)
        assert receipt["child_id"] == snapshot.id
        assert receipt["run_id"] == snapshot.run_id
        assert receipt["status"] == "completed"
        assert any(
            isinstance(event, ToolProgressEvent) and "Inspecting" in event.text
            for event in result.events
        )
        for event in result.events:
            if isinstance(event, SubagentStartedEvent | SubagentFinishedEvent):
                assert roundtrip(event) == event
        assert snapshot.id in store
    async with child.session(id=snapshot.id, store=store) as restored:
        assert restored.parent.session_id == parent_id
        assert restored.parent.call_id == snapshot.call_id
        assert restored.parent.depth == 1
        assert restored.messages[-1].text == "Child answer"
    rendered = str(child_model.requests[0].messages)
    assert "Specialist instructions" in rendered
    assert "Review this task" in rendered
    assert "Secret parent prompt" not in rendered
    assert "Private parent instructions" not in rendered
    assert "Private additive parent context" not in rendered
    child_tools = {tool.name for tool in own_tools(child_model.requests[0].tools)}
    assert child_tools == {"inspect", "answer_status"}


async def test_parent_stream_exposes_child_lifecycle_and_routes_approvals():
    effects = []
    child_callbacks = []

    class Write(Plugin):
        @tool
        async def write(self) -> str:
            effects.append("written")
            return "Written"

    child = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=ToolCall("write"))], "Done"]),
        approvals=Approvals(
            default=Decision.ASK, approver=lambda request: child_callbacks.append(request) or True
        ),
        plugins=[Write()],
    )
    parent = coordinator(child)
    events = []
    async with parent.session() as session:
        async with session.stream("Delegate") as run_stream:
            async for event in run_stream:
                events.append(event)
                if isinstance(event, ApprovalNeededEvent):
                    assert "Subagent review" in event.reason
                    assert event.call.name == "write"
                    await session.approvals.allow(event.request_id)
        assert effects == ["written"]
        assert child_callbacks == []
        requests = [event for event in events if isinstance(event, ApprovalNeededEvent)]
        assert len(requests) == 1
        result = events[-1].result
        recorded = [event for event in result.events if isinstance(event, ApprovalRequestedEvent)]
        assert len(recorded) == 1
        assert recorded[0].scope.startswith("subagent:")
    assert any(isinstance(event, SubagentStartedEvent) for event in events)
    assert any(isinstance(event, SubagentFinishedEvent) for event in events)
    assert any(isinstance(event, SubagentApprovalRequestedEvent) for event in events)


async def test_forwarded_reviewer_denial_keeps_its_source_and_reason_in_the_child():
    class Write(Plugin):
        @tool
        async def write(self) -> str:
            pytest.fail("Denied child tool executed")

    class ChildReviewer:
        async def review(self, _request: ApprovalReviewRequest) -> ApprovalResponse:
            pytest.fail("A child approval must route through its parent")

    class ParentReviewer:
        async def review(self, request: ApprovalReviewRequest) -> ApprovalResponse:
            assert request.approval.scope.startswith("subagent:")
            assert any(entry.message.text == "Delegate" for entry in request.history)
            return ApprovalResponse(Decision.DENY, reason="Read-only task.")

    store = CommitRecorder()
    child_model = ScriptedModel([[ModelChunk(tool_call=ToolCall("write"))], "Blocked"])
    child = Agent(
        model=child_model,
        approvals=Approvals(rules=ApprovalRules(ask=[Write.write]), reviewer=ChildReviewer()),
        plugins=[Write()],
    )

    parent = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=delegate())], "Done"]),
        approvals=Approvals(reviewer=ParentReviewer()),
        plugins=[Subagents({"review": child})],
    )
    async with parent.session(store=store) as session:
        await session.run("Delegate")
        child_id = session.children[0].id

    resolutions = [
        event for event in store.events(child_id) if isinstance(event, ApprovalResolvedEvent)
    ]
    assert len(resolutions) == 1
    assert resolutions[0].source is ApprovalSource.REVIEWER
    assert resolutions[0].reason == "Read-only task."
    tool_message = next(
        message for message in child_model.requests[-1].messages if isinstance(message, ToolMessage)
    )
    assert tool_message.status is ToolStatus.DENIED
    assert tool_message.content == "Reviewer declined this action"


@pytest.mark.parametrize(
    "child_timeout,parent_timeout,status",
    [(0.03, 1.0, ApprovalStatus.INTERRUPTED), (1.0, 0.03, ApprovalStatus.UNAVAILABLE)],
)
async def test_forwarded_approvals_obey_both_child_and_parent_response_deadlines(
    child_timeout, parent_timeout, status
):
    effects = []
    stopped = asyncio.Event()

    class Write(Plugin):
        @tool
        async def write(self) -> str:
            effects.append("written")
            return "written"

    async def respond(request):
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    child = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=ToolCall("write"))], "done"]),
        approvals=Approvals(rules=ApprovalRules(ask=[Write.write]), timeout_seconds=child_timeout),
        plugins=[Write()],
    )
    parent = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=delegate())], "done"]),
        approvals=Approvals(
            default=Decision.ALLOW, approver=respond, timeout_seconds=parent_timeout
        ),
        plugins=[Subagents({"review": child})],
    )
    async with parent.session() as session:
        audit = Audit(session)
        async with asyncio.timeout(3):
            await session.run("delegate")
        assert effects == [] and stopped.is_set()
        records = AuditProjection(audit.events).approvals.records
        assert len(records) == 1 and records[0].resolution.status is status
        assert not session.approvals.pending


async def test_unanswered_child_approval_does_not_execute_tool():
    effects = []

    class Write(Plugin):
        @tool
        async def write(self) -> str:
            effects.append("written")
            return "Written"

    child = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=ToolCall("write"))], "Denied"]),
        approvals=Approvals(default=Decision.ASK),
        plugins=[Write()],
    )
    parent = coordinator(child)
    await parent.run("Delegate")
    assert effects == []


@pytest.mark.parametrize("mode", ["timeout", "abort", "close"])
async def test_cleanup_cancels_child_driver_and_drains_effects(mode):
    started = asyncio.Event()
    cancelled = asyncio.Event()
    cleaned = asyncio.Event()

    async def blocked(request):
        started.set()
        try:
            await asyncio.wait_for(asyncio.Event().wait(), timeout=5)
            yield ModelChunk(text="unreachable")
        finally:
            cancelled.set()

    class Resource(Plugin):
        async def setup(self, scope: PluginScope) -> None:
            scope.effect(cleaned.set)

    child = Agent(model=CallbackModel(blocked), plugins=[Resource()])
    parent = coordinator(child, timeout_seconds=1.0 if mode == "timeout" else 5.0)
    async with parent.session() as session:
        handle = await session.submit("Delegate")
        await asyncio.wait_for(started.wait(), 2)
        if mode == "abort":
            await session.abort()
        elif mode == "close":
            await session.aclose()
        else:
            await asyncio.wait_for(handle.result(), 3)
        assert cancelled.is_set()
        assert cleaned.is_set()
        assert session.children[0].status is (
            SubagentStatus.TIMED_OUT if mode == "timeout" else SubagentStatus.CANCELLED
        )
        assert session.children[0].text


async def test_dynamic_unmount_drains_active_child():
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def blocked(request):
        started.set()
        try:
            await asyncio.wait_for(asyncio.Event().wait(), timeout=5)
            yield ModelChunk()
        finally:
            cancelled.set()

    child = Agent(model=CallbackModel(blocked))
    parent = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=delegate())], "Done"]),
        approvals=Approvals(default=Decision.ALLOW),
    )
    async with parent.session() as session:
        mount = await session.mount(Subagents({"review": child}))
        handle = await session.submit("Delegate")
        await asyncio.wait_for(started.wait(), 2)
        await mount.aclose()
        assert cancelled.is_set()
        assert session.children[0].status is SubagentStatus.CANCELLED
        result = await asyncio.wait_for(handle.result(), 2)
        assert result.tool_calls[0][1].status is ToolStatus.CANCELLED


async def test_parallel_limit_and_session_call_limit():
    active = 0
    maximum = 0

    async def respond(request):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        try:
            await asyncio.sleep(0.01)
            yield ModelChunk(text="Child answer")
        finally:
            active -= 1

    child = Agent(model=CallbackModel(respond))
    parent = coordinator(child, [delegate() for _ in range(5)], max_parallel=2, max_calls=3)
    async with parent.session() as session:
        result = await session.run("Delegate")
        assert maximum == 2
        assert active == 0
        assert len(session.children) == 3
        assert sum(value.status is ToolStatus.ERROR for _, value in result.tool_calls) == 2


@pytest.mark.parametrize("nested_tool", ["delegate", "spawn"])
async def test_default_depth_limit_is_inherited_and_cannot_be_raised_by_child(nested_tool):
    leaf_model = ScriptedModel(["Leaf"])
    leaf = Agent(model=leaf_model)
    store = CommitRecorder()
    middle = Agent(
        model=ScriptedModel(
            [
                [ModelChunk(tool_call=ToolCall(nested_tool, {"agent": "leaf", "task": "Task"}))],
                "Middle",
            ]
        ),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"leaf": leaf}, max_depth=10)],
    )
    parent = coordinator(middle)
    async with parent.session(store=store) as session:
        await session.run("Delegate")
        child_id = session.children[0].id
    assert leaf_model.requests == []
    async with middle.session(id=child_id, store=store) as session:
        assert session.children == ()


async def test_nested_usage_counts_each_model_once():
    leaf = Agent(model=ScriptedModel([[ModelChunk(text="Leaf", usage=ModelUsage(3, 2))]]))
    middle = Agent(
        model=ScriptedModel(
            [
                [ModelChunk(tool_call=delegate("leaf"))],
                [ModelChunk(text="Middle", usage=ModelUsage(2))],
            ]
        ),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"leaf": leaf}, max_depth=2)],
    )
    parent = coordinator(middle, max_depth=2)
    async with parent.session() as session:
        await session.run("Delegate")
        assert session.tree_usage.total_tokens == 7
        assert session.usage.total_tokens == 0


@pytest.mark.parametrize(
    "limit",
    [pytest.param({"max_steps": 1}, id="steps"), pytest.param({"token_budget": 1}, id="tokens")],
)
async def test_child_turn_limits_are_reported(limit):
    child = Agent(
        model=ScriptedModel(
            [[ModelChunk(tool_call=ToolCall("inspect")), ModelChunk(usage=ModelUsage(5))], "Unused"]
        ),
        plugins=[Progress()],
    )
    parent = coordinator(child, **limit)
    async with parent.session() as session:
        await session.run("Delegate")
        assert session.children[0].status is SubagentStatus.LIMITED
        assert session.tree_usage.total_tokens == 5


@pytest.mark.parametrize(
    "configured, requested, effective",
    [(None, 5, 5), (10, 5, 5), (5, 20, 5), (5, None, 5)],
)
async def test_spawn_enforces_the_tighter_token_budget(configured, requested, effective):
    child_model = ScriptedModel(
        [
            [ModelChunk(tool_call=ToolCall("inspect")), ModelChunk(usage=ModelUsage(3, 2))],
            "Over budget",
        ]
    )

    async def drive(request):
        replies = [m for m in request.messages if isinstance(m, ToolMessage)]
        if not replies:
            arguments = {"agent": "review", "task": "Check", "token_budget": requested}
            yield ModelChunk(tool_call=ToolCall("spawn", arguments))
        elif len(replies) == 1:
            child_id = json.loads(replies[0].text)["child_id"]
            yield ModelChunk(tool_call=ToolCall("wait", {"child_id": child_id}))
        else:
            yield ModelChunk(text="Done")

    child = Agent(model=child_model, plugins=[Progress()])
    parent = Agent(
        model=CallbackModel(drive),
        approvals=Approvals(rules=ApprovalRules(allow=[Subagents.spawn, Subagents.wait])),
        plugins=[Subagents({"review": child}, token_budget=configured)],
    )
    result = await parent.run("Review")
    admission, receipt = [json.loads(reply.text) for _, reply in result.tool_calls]
    assert admission["token_budget"] == receipt["token_budget"] == effective
    assert receipt["status"] == "limited"
    assert receipt["stop_reason"] == "token_budget"
    assert len(child_model.requests) == 1
    (run,) = result.state.children
    assert run.requested_token_budget == requested
    assert run.runtime.token_budget == effective
    assert run.usage.total_tokens == 5


async def test_parallel_delegations_keep_independent_token_budgets():
    async def work(request):
        if isinstance(request.messages[-1], ToolMessage):
            yield ModelChunk(text="Finished")
        else:
            yield ModelChunk(tool_call=ToolCall("inspect"))
            yield ModelChunk(usage=ModelUsage(5))

    child = Agent(model=CallbackModel(work), plugins=[Progress()])
    small = ToolCall("delegate", {"agent": "review", "task": "Brief", "token_budget": 3})
    parent = coordinator(child, [small, delegate(task="Full")], token_budget=10)
    result = await parent.run("Review both")
    brief, full = [json.loads(reply.text) for _, reply in result.tool_calls]
    assert (brief["token_budget"], brief["status"]) == (3, "limited")
    assert (full["token_budget"], full["status"]) == (10, "completed")


@pytest.mark.parametrize("invalid", [0, -1, True, 1.5, "5"])
async def test_invalid_token_budget_does_not_admit_a_child(invalid):
    call = ToolCall("spawn", {"agent": "review", "task": "Check", "token_budget": invalid})
    parent = coordinator(Agent(model=ScriptedModel([])), [call])
    result = await parent.run("Review")
    assert result.tool_calls[0][1].status is ToolStatus.ERROR
    assert result.state.children == ()


async def test_budget_replay_checks_the_original_request_even_if_both_values_are_capped():
    arguments = {"agent": "review", "task": "Check", "token_budget": 20}
    original = ToolCall("delegate", arguments, id="stable")
    child_model = ScriptedModel(["Original answer"])
    child = Agent(model=child_model)
    first = await coordinator(child, [original], token_budget=10).run("First")
    restored = SessionState.from_json(first.state.to_json())
    changed = ToolCall("delegate", {**arguments, "token_budget": 30}, id="stable")
    parent = coordinator(child, [changed], token_budget=10)
    result = await parent.run("Replay", state=restored)
    assert result.tool_calls[0][1].status is ToolStatus.ERROR
    assert "token budget" in result.tool_calls[0][1].text
    assert result.state.children == first.state.children
    assert len(child_model.requests) == 1


async def test_persistent_parent_and_child_are_replayable_without_running_models():
    store = CommitRecorder(documents=True)
    child = Agent(model=ScriptedModel(["Child answer"]))
    parent = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=delegate())], "Parent answer"]),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"review": child})],
    )
    async with parent.session(id="parent", store=store) as session:
        result = await session.run("Delegate")
        snapshots = session.children
        assert result.state.children == snapshots
    restored = Agent(model=ScriptedModel([]))
    async with restored.session(id="parent", store=store) as session:
        assert session.children == snapshots
    child_id = snapshots[0].id
    async with restored.session(id=child_id, store=store) as session:
        assert session.parent.session_id == "parent"
        assert session.messages[-1].text == "Child answer"


async def test_interrupted_parent_marks_child_without_repeating_work():
    from harnessed.events import TurnStartedEvent

    store = CommitRecorder()
    started = SubagentStartedEvent("child-one", "review", "task", "turn", "call", 1)
    log = SessionLog("parent", store=store)
    await log.append(TurnStartedEvent("turn", "input"))
    await log.append(started)
    await log.flush()
    agent = Agent(model=ScriptedModel([]))
    async with agent.session(id="parent", store=store) as session:
        assert session.children[0].status is SubagentStatus.INTERRUPTED
    async with agent.session(id="parent", store=store) as session:
        assert session.children[0].status is SubagentStatus.INTERRUPTED
    receipts = [
        event for event in store.events("parent") if isinstance(event, SubagentFinishedEvent)
    ]
    assert len(receipts) == 1


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param({"agent": "unknown", "task": "x"}, id="unknown-agent"),
        pytest.param({"agent": "review", "task": " "}, id="blank-task"),
    ],
)
async def test_invalid_delegations_start_no_children(arguments):
    child = Agent(model=ScriptedModel([]))
    parent = coordinator(child, [ToolCall("delegate", arguments)])
    async with parent.session() as session:
        result = await session.run("Delegate")
        assert session.children == ()
        assert result.tool_calls[0][1].status is ToolStatus.ERROR


async def test_delegate_overrides_ordinary_tool_timeout():
    async def respond(request):
        await asyncio.sleep(0.03)
        yield ModelChunk(text="Child answer")

    parent = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=delegate())], "Parent answer"]),
        loop=ReActLoop(tool_timeout_seconds=0.001),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"review": Agent(model=CallbackModel(respond))})],
    )
    async with parent.session() as session:
        await session.run("Delegate")
        assert session.children[0].status is SubagentStatus.COMPLETED


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"max_parallel": 0}, id="zero-parallel"),
        pytest.param({"max_calls": 0}, id="zero-calls"),
        pytest.param({"max_depth": 0}, id="zero-depth"),
        pytest.param({"timeout_seconds": 0.0}, id="zero-timeout"),
    ],
)
def test_subagent_limits_must_be_positive(options):
    with pytest.raises(ValueError):
        Subagents({"review": Agent()}, **options)


def test_subagents_require_at_least_one_agent():
    with pytest.raises(ValueError):
        Subagents({})


def test_subagents_accept_agents_only():
    with pytest.raises(TypeError):
        Subagents({"bad": object()})


async def test_a_child_link_round_trips_and_stays_within_its_depth_limit():
    link = SubagentLinkedEvent("parent", "turn", "call", "review", 1, 1)
    assert roundtrip(link) == link
    with pytest.raises(ValueError):
        from harnessed.sessions.log import SessionLog

        await SessionLog("child").append(replace(link, depth=2))


async def test_child_failure_is_reported_without_cancelling_sibling():
    async def respond(request):
        if request.messages[-1].text == "fail":
            raise RuntimeError("private provider detail")
        await asyncio.sleep(0)
        yield ModelChunk(text="Success")

    parent = coordinator(
        Agent(model=CallbackModel(respond)), [delegate(task="fail"), delegate(task="succeed")]
    )
    async with parent.session() as session:
        result = await session.run("Delegate")
        assert [item.status for item in session.children] == [
            SubagentStatus.FAILED,
            SubagentStatus.COMPLETED,
        ]
        assert "private provider detail" not in result.tool_calls[0][1].text
        assert result.tool_calls[1][1].status is ToolStatus.OK


@pytest.mark.parametrize("mode", ["pause", "stop"])
async def test_graceful_parent_controls_wait_for_child(mode):
    started = asyncio.Event()
    release = asyncio.Event()
    requested = asyncio.Event()

    async def respond(request):
        started.set()
        await asyncio.wait_for(release.wait(), timeout=5)
        yield ModelChunk(text="Done")

    def changed(event: SessionControlChangedEvent) -> None:
        if event.state in (ControlState.PAUSING, ControlState.STOPPING):
            requested.set()

    parent = coordinator(Agent(model=CallbackModel(respond)))
    async with parent.session() as session:
        session.scope.on(SessionControlChangedEvent, changed)
        handle = await session.submit("Delegate")
        await asyncio.wait_for(started.wait(), 2)
        control = asyncio.create_task(session.pause() if mode == "pause" else session.stop())
        await asyncio.wait_for(requested.wait(), 2)
        assert not control.done()
        release.set()
        await asyncio.wait_for(control, 2)
        assert session.children[0].status is SubagentStatus.COMPLETED
        if mode == "pause":
            await session.resume()
        await asyncio.wait_for(handle.result(), 2)


async def test_always_grants_are_scoped_to_child_and_parent_revocation_is_effective():
    effects = []
    parent_session = []

    class Write(Plugin):
        @tool
        async def write(self) -> str:
            effects.append("written")
            if len(effects) == 2:
                session = parent_session[0]
                await session.approvals.revoke(session.approvals.grants[0].request_id)
            return "Written"

    store = CommitRecorder()
    child = Agent(
        model=ScriptedModel(
            [*[[ModelChunk(tool_call=ToolCall("write"))] for _ in range(3)], "Done"]
        ),
        approvals=Approvals(default=Decision.ASK),
        plugins=[Write()],
    )
    parent = coordinator(child)
    requests = []
    async with parent.session(store=store) as session:
        parent_session.append(session)
        async with session.stream("Delegate") as run_stream:
            async for event in run_stream:
                if isinstance(event, ApprovalNeededEvent):
                    requests.append(event)
                    if len(requests) == 1:
                        await session.approvals.allow(event.request_id, remember=True)
                    else:
                        await session.approvals.deny(event.request_id)
        assert len(requests) == 2
        assert len(effects) == 2
        assert not session.approvals.grants
        child_id = session.children[0].id
    async with child.session(id=child_id, store=store) as session:
        assert not session.approvals.grants
    decisions = [
        event.decision
        for event in store.events(child_id)
        if isinstance(event, ApprovalResolvedEvent)
    ]
    assert decisions == [Decision.ALLOW, Decision.ALLOW, Decision.DENY]


async def test_parent_grants_do_not_authorize_a_sibling_child():
    class Write(Plugin):
        @tool
        async def write(self) -> str:
            return "Written"

    child = Agent(
        model=ScriptedModel(
            [
                [ModelChunk(tool_call=ToolCall("write"))],
                "One",
                [ModelChunk(tool_call=ToolCall("write"))],
                "Two",
            ]
        ),
        approvals=Approvals(default=Decision.ASK),
        plugins=[Write()],
    )
    parent = coordinator(child, [delegate(), delegate()], max_parallel=1)
    requests = []
    async with parent.session() as session:
        async with session.stream("Delegate") as run_stream:
            async for event in run_stream:
                if isinstance(event, ApprovalNeededEvent):
                    requests.append(event)
                    await session.approvals.allow(event.request_id, remember=True)
        assert len(requests) == 2
        assert len(session.approvals.grants) == 2
        assert len({item.scope for item in session.approvals.grants}) == 2


async def test_stable_call_identity_returns_recorded_receipt_without_starting_child_twice():
    call = delegate(id="stable-call")
    child_model = ScriptedModel(["Only child answer"])
    child = Agent(model=child_model)
    parent = Agent(
        model=ScriptedModel(
            [[ModelChunk(tool_call=call)], "One", [ModelChunk(tool_call=call)], "Two"]
        ),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"review": child})],
    )
    async with parent.session() as session:
        first = await session.run("One")
        second = await session.run("Two")
        assert first.tool_calls[0][1] == second.tool_calls[0][1]
        assert len(session.children) == 1
        assert len(child_model.requests) == 1


async def test_child_projection_rejects_invalid_receipt_sequences():

    started = SubagentStartedEvent("child", "review", "task", "turn", "call", 1)
    finished = SubagentFinishedEvent("child", SubagentStatus.COMPLETED)
    log = SessionLog("parent")
    with pytest.raises(ValueError):
        await log.append(finished)
    await log.append(started)
    with pytest.raises(ValueError):
        await log.append(started)
    await log.append(finished)
    with pytest.raises(ValueError):
        await log.append(finished)


async def test_repeated_cancellation_does_not_interrupt_child_cleanup():
    started = asyncio.Event()
    cleaning = asyncio.Event()
    release = asyncio.Event()
    cleaned = asyncio.Event()

    class Resource(Plugin):
        async def setup(self, scope: PluginScope) -> None:
            async def cleanup():
                cleaning.set()
                await asyncio.wait_for(release.wait(), timeout=5)
                cleaned.set()

            scope.effect(cleanup)

    async def blocked(request):
        started.set()
        await asyncio.wait_for(asyncio.Event().wait(), timeout=5)
        yield ModelChunk()

    child = Agent(model=CallbackModel(blocked), plugins=[Resource()])
    parent = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=delegate())], "Done"]),
        approvals=Approvals(default=Decision.ALLOW),
    )
    async with parent.session() as session:
        mount = await session.mount(Subagents({"review": child}))
        handle = await session.submit("Delegate")
        await asyncio.wait_for(started.wait(), 2)
        unmount = asyncio.create_task(mount.aclose())
        await asyncio.wait_for(cleaning.wait(), 2)
        unmount.cancel()
        await asyncio.sleep(0)
        unmount.cancel()
        await asyncio.sleep(0)
        assert not unmount.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(unmount, timeout=2)
        assert cleaned.is_set()
        result = await asyncio.wait_for(handle.result(), 2)
        assert result.tool_calls[0][1].status is ToolStatus.CANCELLED


async def test_reused_call_identity_cannot_change_its_task():
    child_model = ScriptedModel(["Original answer"])
    parent = Agent(
        model=ScriptedModel(
            [
                [ModelChunk(tool_call=delegate(task="Original", id="same"))],
                "One",
                [ModelChunk(tool_call=delegate(task="Changed", id="same"))],
                "Two",
            ]
        ),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"review": Agent(model=child_model)})],
    )
    async with parent.session() as session:
        await session.run("One")
        second = await session.run("Two")
        assert second.tool_calls[0][1].status is ToolStatus.ERROR
        assert "different agent or task" in second.tool_calls[0][1].text
        assert len(child_model.requests) == 1


async def test_snapshot_restoration_preserves_receipts_call_limits_and_parent_links():
    store = CommitRecorder()
    child_model = ScriptedModel([[ModelChunk(text="Child answer", usage=ModelUsage(7))]])
    child = Agent(model=child_model)
    parent = coordinator(child, [delegate(id="stable")], max_calls=1)
    async with parent.session(store=store) as session:
        first = await session.run("Delegate once")
    state = SessionState.from_json(first.state.to_json())
    restored = Agent(
        model=ScriptedModel(
            [
                [ModelChunk(tool_call=delegate(id="stable")), ModelChunk(tool_call=delegate())],
                "Restored",
            ]
        ),
        approvals=Approvals(rules=ApprovalRules(allow=[Subagents.delegate])),
        plugins=[Subagents({"review": child}, max_calls=1)],
    )
    async with restored.session(state=state) as session:
        result = await session.run("Continue")
        assert session.children == first.state.children
        assert session.tree_usage.total_tokens == 7
        assert result.tool_calls[0][1] == first.tool_calls[0][1]
        assert "call limit" in result.tool_calls[1][1].text
        assert len(child_model.requests) == 1
    link = store.checkpoint(state.children[0].id).parent
    assert link is not None and link.call_id == "stable"


async def test_start_and_receipt_are_committed_before_crossing_session_boundaries():
    store = CommitRecorder()

    async def child_response(request):
        starts = [e for e in store.events("parent") if isinstance(e, SubagentStartedEvent)]
        assert len(starts) == 1
        (stored_child,) = store.checkpoint("parent").children
        assert stored_child.id == starts[0].child_session_id
        child_checkpoint = store.checkpoint(stored_child.id)
        assert child_checkpoint.parent is not None
        assert child_checkpoint.parent.session_id == "parent"
        yield ModelChunk(text="Child answer")

    calls = 0

    async def parent_response(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            yield ModelChunk(tool_call=delegate())
        else:
            receipts = [
                event
                for event in store.events("parent")
                if isinstance(event, SubagentFinishedEvent)
            ]
            assert len(receipts) == 1
            assert receipts[0].text == "Child answer"
            yield ModelChunk(text="Parent answer")

    child = Agent(model=CallbackModel(child_response))
    parent = Agent(
        model=CallbackModel(parent_response),
        approvals=Approvals(rules=ApprovalRules(allow=[Subagents.delegate])),
        plugins=[Subagents({"review": child})],
    )
    async with parent.session(id="parent", store=store) as session:
        result = await session.run("Delegate")
        assert result.text == "Parent answer"
        assert result.state.children[0].status is SubagentStatus.COMPLETED


@pytest.mark.parametrize("reopen", [False, True])
async def test_fork_and_followup_keep_conversation_and_independent_run_receipts(reopen):
    specialist = ScriptedModel(
        [
            [ModelChunk(text="First finding", usage=ModelUsage(3))],
            [ModelChunk(text="Windows finding", usage=ModelUsage(5))],
        ]
    )
    calls = []
    first_call = ToolCall(
        "delegate", {"agent": "review", "task": "Check B", "fork": True}, id="first"
    )

    async def respond(request):
        if calls:
            yield ModelChunk(tool_call=calls.pop(0))
        else:
            yield ModelChunk(text="Parent finished")

    parent = Agent(
        model=CallbackModel(respond),
        instructions="Parent configuration",
        plugins=[
            Subagents({"review": Agent(model=specialist, instructions="Child configuration")})
        ],
        approvals=Approvals(default=Decision.ALLOW),
    )
    store = CommitRecorder(documents=True) if reopen else None
    async with AsyncExitStack() as stack:
        session = await stack.enter_async_context(parent.session(id="source", store=store))
        await session.run("Earlier discussion")
        calls.append(first_call)
        result = await session.run("Current constraints")
        receipt = json.loads(result.tool_calls[0][1].text)
        child_id = receipt["child_id"]
        assert receipt["run_id"] == "first"
        before = [m.text for m in specialist.requests[0].messages]
        assert "Earlier discussion" in before and "Current constraints" in before
        assert "Child configuration" in str(before) and "Parent configuration" not in str(before)
        assert before[-1] == "Check B"
        if reopen:
            await stack.aclose()
            session = await stack.enter_async_context(parent.session(id="source", store=store))
        follow = ToolCall(
            "followup",
            {"child_id": child_id, "task": "Check Windows", "token_budget": 12},
            id="second",
        )
        calls.extend(
            [
                follow,
                ToolCall("wait", {"child_id": child_id, "run_id": "second"}),
                ToolCall("wait", {"child_id": child_id}),
                follow,
                ToolCall("wait", {"child_id": child_id, "run_id": "unknown"}),
            ]
        )
        result = await session.run("Only the parent sees this")
        admitted, second, first, replay, unknown = [r for _, r in result.tool_calls]
        assert json.loads(admitted.text)["run_id"] == "second"
        assert json.loads(second.text)["token_budget"] == 12
        assert json.loads(first.text)["token_budget"] is None
        assert json.loads(second.text)["text"] == "Windows finding"
        assert json.loads(first.text)["text"] == "First finding"
        assert json.loads(replay.text)["run_id"] == "second"
        assert unknown.status is ToolStatus.ERROR
        assert len(specialist.requests) == 2
        after = [m.text for m in specialist.requests[1].messages]
        assert "First finding" in after and after[-1] == "Check Windows"
        assert "Only the parent sees this" not in after
        assert session.tree_usage.total_tokens == 8
        runs = SessionState.from_json(result.state.to_json()).children[0].runs
        assert [run.runtime.token_budget for run in runs] == [None, 12]
        assert [(r.run_id, r.text) for r in runs] == [
            ("first", "First finding"),
            ("second", "Windows finding"),
        ]


async def test_fork_carries_referenced_assets_and_model_neutral_assistant_messages():
    replay = ProviderState(format="test", version=1, provider="parent", model="parent", data={})
    answer = AssistantMessage(
        "Previous answer", reasoning="Private reasoning", provider_state=replay
    )
    inherited = SessionState.from_messages([UserMessage("Earlier question"), answer])
    specialist = ScriptedModel(["Inspected"])
    call = ToolCall("delegate", {"agent": "review", "task": "Inspect image", "fork": True})
    parent = coordinator(Agent(model=specialist), [call])
    store = CommitRecorder()
    async with parent.session(state=inherited, store=store) as session:
        image = await session.assets.put(b"picture", media_type="image/png")
        result = await session.run(UserMessage((ImageReference(image),)))
        (child,) = result.state.children
    async with Agent(model=ScriptedModel([])).session(id=child.id, store=store) as session:
        state = session.state()
    assert [(asset.ref, asset.data) for asset in state.assets] == [(image, b"picture")]
    (forked,) = [entry.message for entry in state.history if entry.message.id == answer.id]
    assert forked == replace(answer, reasoning="", provider_state=None)
    assert inherited.history[-1].message == answer


async def test_forwarded_human_request_bypasses_the_parent_reviewer():
    class Release(Plugin):
        @tool
        def release(self) -> str:
            pytest.fail("A child may not proceed without confirmation")

    class AutomaticReviewer:
        async def review(self, request: ApprovalReviewRequest) -> ApprovalResponse:
            pytest.fail("The parent must honor the child's human requirement")

    questions = []

    def confirm(request):
        questions.append(request)
        return request.deny()

    child = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=ToolCall("release"))], "Blocked"]),
        approvals=Approvals(rules=ApprovalRules(human=[Release.release])),
        plugins=[Release()],
    )
    parent = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=delegate())], "Done"]),
        approvals=Approvals(reviewer=AutomaticReviewer(), approver=confirm),
        plugins=[Subagents({"review": child})],
    )
    await parent.run("Delegate")
    assert len(questions) == 1
    assert questions[0].human and questions[0].scope.startswith("subagent:")
