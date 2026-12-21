import asyncio
import json

import pytest

from harnessed import Agent, ApprovalRules, Approvals, Decision, Plugin, PluginScope, tool
from harnessed.events import (
    ApprovalNeededEvent,
    ChildActivity,
    ChildReportState,
    InboxAddedEvent,
    SubagentFinishedEvent,
    SubagentStartedEvent,
    SubagentStatus,
    SubagentUpdatedEvent,
    ToolCallFinishedEvent,
)
from harnessed.models import InputOrigin, ModelChunk, ToolCall, ToolMessage, ToolStatus
from harnessed.plugins import Subagents
from harnessed.sessions import SessionCommit, SessionState
from harnessed.sessions.hooks import SessionAppended
from harnessed.testing import CallbackModel, ScriptedModel
from tests._commits import CommitRecorder, Writes
from tests._coordination import release_on_exit


def _spawn(task="Review the code", *, id=None):
    return ToolCall("spawn", {"agent": "review", "task": task}, **({"id": id} if id else {}))


def _parent(child, model, **limits):
    return Agent(
        model=model,
        approvals=Approvals(
            rules=ApprovalRules(
                allow=[
                    Subagents.spawn,
                    Subagents.status,
                    Subagents.wait,
                    Subagents.send,
                    Subagents.cancel,
                ]
            )
        ),
        plugins=[Subagents({"review": child}, **limits)],
    )


async def test_spawn_returns_before_child_and_completion_wakes_idle_coordinator():
    started, release, notified = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def child_response(request):
        started.set()
        await asyncio.wait_for(release.wait(), 3)
        yield ModelChunk(text="Child result")

    calls = 0

    async def parent_response(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            yield ModelChunk(tool_call=_spawn())
        elif calls == 2:
            yield ModelChunk(text="Coordinator worked independently")
        else:
            assert request.messages[-1].origin is InputOrigin.SUBAGENT
            notification = json.loads(request.messages[-1].text)
            assert notification["type"] == "subagent.finished"
            assert notification["data"]["text"] == "Child result"
            notified.set()
            yield ModelChunk(text="Handled result")

    store = CommitRecorder(documents=True)
    parent = _parent(Agent(model=CallbackModel(child_response)), CallbackModel(parent_response))
    async with parent.session(id="parent", store=store) as session:
        first = await asyncio.wait_for(session.run("Start"), 2)
        await asyncio.wait_for(started.wait(), 2)
        assert first.text == "Coordinator worked independently"
        assert session.children[0].status is SubagentStatus.RUNNING
        state = SessionState.from_json(session.state().to_json())
        assert state.children == session.children
        await session.flush()
        assert store.checkpoint("parent").children[0].status is SubagentStatus.RUNNING
        release.set()
        await asyncio.wait_for(notified.wait(), 2)
        await asyncio.wait_for(session.wait_until_idle(), 2)
        assert session.children[0].status is SubagentStatus.COMPLETED
        assert session.children[0].runtime.steps_completed == 1
    restored_agent = Agent(model=ScriptedModel([]))
    async with restored_agent.session(id="parent", store=store) as restored:
        assert restored.children[0].text == "Child result"
    async with Agent(model=ScriptedModel([])).session(state=state) as copied:
        assert copied.children[0].status is SubagentStatus.INTERRUPTED


@pytest.mark.parametrize(
    ("timeout_seconds", "save_delay", "states", "first_tool_running"),
    [
        pytest.param(0.0, 0.0, ["pending", "pending"], True, id="poll"),
        pytest.param(5.0, 0.0, ["answered"], False, id="wait"),
        pytest.param(5.0, 0.2, ["answered"], False, id="slow-checkpoints"),
    ],
)
async def test_status_asks_child_coalesces_requests_and_does_not_finish_task(
    timeout_seconds, save_delay, states, first_tool_running
):
    coordination_timeout = 15
    blocked, release, continue_work, report_notified = [asyncio.Event() for _ in range(4)]
    child_requests = []
    child_id = None
    status_requested = asyncio.Event()

    class Work(Plugin):
        @tool(readonly=True)
        async def work(self):
            blocked.set()
            await asyncio.wait_for(release.wait(), coordination_timeout)
            return "First part complete"

    async def child_response(request):
        child_requests.append(request)
        if len(child_requests) == 1:
            yield ModelChunk(tool_call=ToolCall("work"))
        elif len(child_requests) == 2:
            inquiries = [
                json.loads(message.text)
                for message in request.messages
                if message.text.startswith('{"type": "subagent.status.request"')
            ]
            assert len(inquiries) == 1
            assert any(message.text == "Focus on refresh races" for message in request.messages)
            yield ModelChunk(
                tool_call=ToolCall(
                    "answer_status",
                    {"request_id": "another-child-request", "message": "Invalid"},
                )
            )
            yield ModelChunk(
                tool_call=ToolCall(
                    "answer_status",
                    {
                        "request_id": inquiries[0]["request_id"],
                        "message": "Login checked; inspecting refresh races.",
                    },
                )
            )
        else:
            results = [message for message in request.messages if isinstance(message, ToolMessage)]
            assert [message.status for message in results[-2:]] == [ToolStatus.ERROR, ToolStatus.OK]
            await asyncio.wait_for(continue_work.wait(), coordination_timeout)
            yield ModelChunk(text="Final task result")

    async def parent_response(request):
        nonlocal child_id
        last = request.messages[-1]
        if last.text == "Start":
            yield ModelChunk(tool_call=_spawn())
        elif isinstance(last, ToolMessage):
            payload = json.loads(last.text)
            if child_id is None:
                child_id = payload["child_id"]
            yield ModelChunk(text="Coordinator continues")
        elif last.text == "Ask":
            yield ModelChunk(
                tool_call=ToolCall(
                    "send",
                    {
                        "child_id": child_id,
                        "message": "Focus on refresh races",
                    },
                )
            )
            yield ModelChunk(
                tool_call=ToolCall(
                    "status",
                    {
                        "child_id": child_id,
                        "timeout_seconds": timeout_seconds,
                    },
                )
            )
            if timeout_seconds == 0:
                yield ModelChunk(
                    tool_call=ToolCall(
                        "status",
                        {
                            "child_id": child_id,
                            "timeout_seconds": 0,
                        },
                    )
                )
        else:
            notification = json.loads(last.text)
            if notification["type"] == "subagent.status":
                assert notification["data"]["text"] == "Login checked; inspecting refresh races."
                report_notified.set()
            yield ModelChunk(text="Notification handled")

    def requested(event: SessionAppended):
        if isinstance(event.event, SubagentUpdatedEvent):
            report = event.event.runtime.report
            if report is not None and report.state is ChildReportState.PENDING:
                status_requested.set()
                if timeout_seconds:
                    release.set()

    parent = _parent(
        Agent(model=CallbackModel(child_response), plugins=[Work()]),
        CallbackModel(parent_response),
    )
    store = CommitRecorder()

    async def delayed_save(commit: SessionCommit) -> None:
        await asyncio.sleep(save_delay)
        await store.write(commit)

    async with parent.session(store=Writes(delayed_save)) as session:
        session.scope.on(SessionAppended, requested)
        await session.run("Start")
        await asyncio.wait_for(blocked.wait(), coordination_timeout)
        result = await asyncio.wait_for(session.run("Ask"), coordination_timeout)
        reports = [
            json.loads(value.text)["report"]
            for call, value in result.tool_calls
            if call.name == "status"
        ]
        assert status_requested.is_set()
        assert [report["state"] for report in reports] == states
        assert len({report["request_id"] for report in reports}) == 1
        in_first_tool = (
            session.children[0].runtime.activity is ChildActivity.TOOL and len(child_requests) == 1
        )
        assert in_first_tool is first_tool_running
        assert not report_notified.is_set()
        if first_tool_running:
            release.set()
            await asyncio.wait_for(report_notified.wait(), coordination_timeout)
            await asyncio.wait_for(session.wait_until_idle(), coordination_timeout)
        assert session.children[0].status is SubagentStatus.RUNNING
        assert session.children[0].runtime.report.text == "Login checked; inspecting refresh races."
        await session.flush()
        stored = store.checkpoint(session.id)
        assert stored.children[0].runtime.report == session.children[0].runtime.report
        continue_work.set()
        async with asyncio.timeout(coordination_timeout):
            async for _event in session.subscribe():
                if session.children[0].status is SubagentStatus.COMPLETED:
                    break
        assert session.children[0].text == "Final task result"
        assert len(child_requests) == 3


async def abort_parent(session, mount):
    await session.abort()


async def close_parent(session, mount):
    await session.aclose()


async def unmount_subagents(session, mount):
    await mount.aclose()


async def cancel_child(session, mount):
    result = await session.run("Cancel")
    return json.loads(result.tool_calls[0][1].text)["status"]


@pytest.mark.parametrize(
    ("end", "cancel_status"),
    [
        pytest.param(abort_parent, None, id="abort"),
        pytest.param(close_parent, None, id="close"),
        pytest.param(unmount_subagents, None, id="unmount"),
        pytest.param(cancel_child, "cancelled", id="cancel"),
    ],
)
async def test_background_children_are_drained_even_when_parent_is_idle(end, cancel_status):
    started, cleaned = asyncio.Event(), asyncio.Event()
    child_id = None

    async def child_response(request):
        started.set()
        try:
            await asyncio.wait_for(asyncio.Event().wait(), 3)
            yield ModelChunk(text="unreachable")
        finally:
            cleaned.set()

    async def parent_response(request):
        nonlocal child_id
        last = request.messages[-1]
        if last.text == "Start":
            yield ModelChunk(tool_call=_spawn())
        elif last.text == "Cancel":
            yield ModelChunk(tool_call=ToolCall("cancel", {"child_id": child_id}))
        else:
            if isinstance(last, ToolMessage) and child_id is None:
                child_id = json.loads(last.text)["child_id"]
            yield ModelChunk(text="Done")

    parent = Agent(
        model=CallbackModel(parent_response), approvals=Approvals(default=Decision.ALLOW)
    )
    async with parent.session() as session:
        mount = await session.mount(
            Subagents({"review": Agent(model=CallbackModel(child_response))})
        )
        await session.run("Start")
        await asyncio.wait_for(started.wait(), 2)
        assert await asyncio.wait_for(end(session, mount), 2) == cancel_status
        assert cleaned.is_set()
        assert session.children[0].status is SubagentStatus.CANCELLED


async def test_wait_timeout_keeps_child_running_and_spawn_limits_include_queued_children():
    started = asyncio.Event()

    async def child_response(request):
        started.set()
        await asyncio.wait_for(asyncio.Event().wait(), 3)
        yield ModelChunk(text="unreachable")

    child_ids = []
    calls = 0

    async def parent_response(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            for _ in range(3):
                yield ModelChunk(tool_call=_spawn())
        elif calls == 2:
            results = [message for message in request.messages if isinstance(message, ToolMessage)]
            child_ids.extend(json.loads(message.text)["child_id"] for message in results[:2])
            assert results[2].status is ToolStatus.ERROR
            yield ModelChunk(
                tool_call=ToolCall("wait", {"child_id": child_ids[0], "timeout_seconds": 0})
            )
        else:
            assert json.loads(request.messages[-1].text)["status"] == "running"
            yield ModelChunk(text="Continue independently")

    parent = _parent(
        Agent(model=CallbackModel(child_response)),
        CallbackModel(parent_response),
        max_parallel=1,
        max_calls=2,
    )
    async with parent.session() as session:
        result = await session.run("Start")
        await asyncio.wait_for(started.wait(), 2)
        assert result.text == "Continue independently"
        assert len(session.children) == 2
        assert session.children[1].runtime.activity is ChildActivity.QUEUED
        assert all(child.status is SubagentStatus.RUNNING for child in session.children)


async def test_tools_are_only_registered_by_the_optional_plugin():
    model = ScriptedModel(["Plain agent"])
    await Agent(model=model).run("Hello")
    forbidden = {
        "spawn",
        "status",
        "send",
        "wait",
        "cancel",
        "delegate",
        "followup",
        "answer_status",
    }
    assert forbidden.isdisjoint(tool.name for tool in model.requests[0].tools)


async def test_abort_during_start_admission_records_a_terminal_child():
    admitting = asyncio.Event()

    async def hold_start(event: SubagentStartedEvent):
        admitting.set()
        await asyncio.wait_for(asyncio.Event().wait(), 3)

    child_model = ScriptedModel(["Must not start"])
    parent = _parent(
        Agent(model=child_model),
        ScriptedModel([[ModelChunk(tool_call=_spawn())], "unused"]),
    )
    async with parent.session() as session:
        session.scope.on(SubagentStartedEvent, hold_start)
        handle = await session.submit("Start")
        await asyncio.wait_for(admitting.wait(), 2)
        await asyncio.wait_for(session.abort(), 2)
        await asyncio.wait_for(handle.result(), 2)
        assert session.children[0].status is SubagentStatus.CANCELLED
        assert child_model.requests == []


async def test_status_while_awaiting_child_approval_returns_facts_then_terminal_unavailable():
    approval_requested, approve, completed = [asyncio.Event() for _ in range(3)]
    effects = []
    child_id = None

    class Write(Plugin):
        @tool
        async def write(self):
            effects.append("written")
            return "Written"

    async def approver(request):
        assert "Subagent review" in request.reason
        approval_requested.set()
        await asyncio.wait_for(approve.wait(), 3)
        return True

    async def parent_response(request):
        nonlocal child_id
        last = request.messages[-1]
        if last.text == "Start":
            yield ModelChunk(tool_call=_spawn())
        elif last.text == "Ask":
            yield ModelChunk(
                tool_call=ToolCall("status", {"child_id": child_id, "timeout_seconds": 0})
            )
        else:
            if isinstance(last, ToolMessage) and child_id is None:
                child_id = json.loads(last.text)["child_id"]
            elif last.text.startswith('{"type": "subagent.finished"'):
                completed.set()
            yield ModelChunk(text="Continue")

    parent = Agent(
        model=CallbackModel(parent_response),
        approvals=Approvals(
            rules=ApprovalRules(allow=[Subagents.spawn, Subagents.status, Subagents.wait]),
            approver=approver,
        ),
        plugins=[
            Subagents(
                {
                    "review": Agent(
                        model=ScriptedModel(
                            [[ModelChunk(tool_call=ToolCall("write"))], "Child done"]
                        ),
                        plugins=[Write()],
                        approvals=Approvals(default=Decision.ASK),
                    )
                }
            )
        ],
    )
    async with parent.session() as session:
        await session.run("Start")
        await asyncio.wait_for(approval_requested.wait(), 2)
        result = await session.run("Ask")
        status = json.loads(result.tool_calls[0][1].text)
        assert status["activity"] == "waiting_approval"
        assert status["report"]["state"] == "pending"
        assert effects == []
        approve.set()
        await asyncio.wait_for(completed.wait(), 2)
        assert effects == ["written"]
        assert session.children[0].runtime.report.state is ChildReportState.UNAVAILABLE


async def test_queued_child_accepts_guidance_and_status_without_starting_an_extra_turn():
    first_started, release_first, second_completed = [asyncio.Event() for _ in range(3)]
    child_requests = []
    ids = []
    parent_calls = 0

    async def child_response(request):
        child_requests.append(request)
        if request.messages[-1].text == "First":
            first_started.set()
            await asyncio.wait_for(release_first.wait(), 3)
        yield ModelChunk(text="Task done")

    async def parent_response(request):
        nonlocal parent_calls
        parent_calls += 1
        if parent_calls == 1:
            yield ModelChunk(tool_call=_spawn("First"))
            yield ModelChunk(tool_call=_spawn("Second"))
        elif parent_calls == 2:
            ids.extend(
                json.loads(message.text)["child_id"]
                for message in request.messages
                if isinstance(message, ToolMessage)
            )
            yield ModelChunk(
                tool_call=ToolCall("send", {"child_id": ids[1], "message": "Guidance"})
            )
            yield ModelChunk(
                tool_call=ToolCall("status", {"child_id": ids[1], "timeout_seconds": 0})
            )
        else:
            if request.messages[-1].text.startswith('{"type": "subagent.finished"'):
                message = json.loads(request.messages[-1].text)
                if message["child_id"] == ids[1]:
                    second_completed.set()
            yield ModelChunk(text="Parent done")

    parent = _parent(
        Agent(model=CallbackModel(child_response)),
        CallbackModel(parent_response),
        max_parallel=1,
    )
    async with parent.session() as session:
        await session.run("Start")
        await asyncio.wait_for(first_started.wait(), 2)
        assert len(child_requests) == 1
        assert session.children[1].runtime.report.state is ChildReportState.PENDING
        release_first.set()
        await asyncio.wait_for(second_completed.wait(), 2)
        second_messages = child_requests[1].messages
        assert "Second" in [message.text for message in second_messages]
        assert "Guidance" in [message.text for message in second_messages]
        assert any(
            '"type": "subagent.status.request"' in message.text for message in second_messages
        )
        assert session.children[1].status is SubagentStatus.COMPLETED


class DrainScenario:
    def __init__(
        self, *, slow_startup: bool, parent_fails: bool, notification_timing: str | None
    ) -> None:
        self.slow_startup = slow_startup
        self.parent_fails = parent_fails
        self.notification_timing = notification_timing
        self.started = asyncio.Event()
        self.cleaned = asyncio.Event()
        self.notified = asyncio.Event()
        self.startup_entered = asyncio.Event()
        self.startup_cleaned = asyncio.Event()
        self.notification_queued = asyncio.Event()
        self.parent_finished = asyncio.Event()
        self.parent_calls = 0

    def agent(self) -> Agent:
        scenario = self

        class SlowStartup(Plugin):
            async def setup(self, scope: PluginScope) -> None:
                scenario.startup_entered.set()
                try:
                    await asyncio.wait_for(asyncio.Event().wait(), 3)
                finally:
                    scenario.startup_cleaned.set()

        return _parent(
            Agent(
                model=CallbackModel(self.child_response),
                plugins=[SlowStartup()] if self.slow_startup else (),
            ),
            CallbackModel(self.parent_response),
            timeout_seconds=5 if self.parent_fails else 0.1,
        )

    def watch(self, session) -> None:
        session.scope.on(InboxAddedEvent, self.notification_admitted)
        session.scope.on(ToolCallFinishedEvent, self.wait_for_early_notification)
        session.scope.on(SubagentFinishedEvent, self.defer_late_notification)

    async def child_response(self, request):
        self.started.set()
        try:
            await asyncio.wait_for(asyncio.Event().wait(), 3)
            yield ModelChunk(text="unreachable")
        finally:
            self.cleaned.set()

    async def parent_response(self, request):
        self.parent_calls += 1
        if self.parent_calls == 1:
            yield ModelChunk(tool_call=_spawn())
        elif self.parent_fails:
            await asyncio.wait_for(self.started.wait(), 2)
            raise RuntimeError("Coordinator failed")
        else:
            notifications = [
                json.loads(message.text)
                for message in request.messages
                if message.text.startswith('{"type": "subagent.finished"')
            ]
            if notifications:
                assert len(notifications) == 1
                assert notifications[0]["data"]["status"] == "timed_out"
                self.notified.set()
                yield ModelChunk(text="Child timed out")
            else:
                yield ModelChunk(text="Continue")

    def notification_admitted(self, event) -> None:
        if event.message.text.startswith('{"type": "subagent.finished"'):
            self.notification_queued.set()

    async def wait_for_early_notification(self, event) -> None:
        if self.notification_timing == "during_turn" and event.call.name == "spawn":
            await asyncio.wait_for(self.notification_queued.wait(), 2)

    async def defer_late_notification(self, event) -> None:
        if self.notification_timing == "after_turn":
            await asyncio.wait_for(self.parent_finished.wait(), 2)


@pytest.mark.parametrize(
    ("slow_startup", "child_can_start"),
    [pytest.param(False, True, id="timeout"), pytest.param(True, False, id="startup_timeout")],
)
@pytest.mark.parametrize(
    ("notification_timing", "notified_during_turn"),
    [("during_turn", True), ("after_turn", False)],
)
async def test_background_timeout_drains_children(
    slow_startup, child_can_start, notification_timing, notified_during_turn
):
    scenario = DrainScenario(
        slow_startup=slow_startup, parent_fails=False, notification_timing=notification_timing
    )
    async with scenario.agent().session() as session:
        scenario.watch(session)
        with release_on_exit(scenario.parent_finished):
            await session.run("Start")
            assert scenario.notified.is_set() is notified_during_turn
        await asyncio.wait_for(scenario.notified.wait(), 2)
        assert session.children[0].status is SubagentStatus.TIMED_OUT
        assert scenario.cleaned.is_set() == scenario.started.is_set()
        assert scenario.startup_cleaned.is_set() == scenario.startup_entered.is_set()
        assert child_can_start or not scenario.started.is_set()


async def test_parent_failure_drains_background_children():
    scenario = DrainScenario(slow_startup=False, parent_fails=True, notification_timing=None)
    async with scenario.agent().session() as session:
        scenario.watch(session)
        with pytest.raises(RuntimeError, match="Coordinator failed"):
            await asyncio.wait_for(session.run("Start"), 2)
        assert session.children[0].status is SubagentStatus.CANCELLED
        assert scenario.cleaned.is_set() == scenario.started.is_set()
        assert scenario.startup_cleaned.is_set() == scenario.startup_entered.is_set()


async def test_a_session_responder_approves_a_turn_started_by_a_child_notification():
    release = asyncio.Event()

    class Publish(Plugin):
        @tool
        async def publish(self) -> str:
            return "Published."

    async def child_response(request):
        await asyncio.wait_for(release.wait(), 3)
        yield ModelChunk(text="Child result")

    calls = 0

    async def parent_response(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            yield ModelChunk(tool_call=_spawn())
        elif calls == 2:
            yield ModelChunk(text="Waiting for the review")
        elif calls == 3:
            yield ModelChunk(tool_call=ToolCall("publish"))
        else:
            yield ModelChunk(text="Published the review")

    parent = Agent(
        model=CallbackModel(parent_response),
        approvals=Approvals(rules=ApprovalRules(allow=[Subagents.spawn], ask=[Publish.publish])),
        plugins=[Subagents({"review": Agent(model=CallbackModel(child_response))}), Publish()],
    )
    async with parent.session() as session, session.approvals.responder():
        await asyncio.wait_for(session.run("Start"), 2)
        needed = asyncio.Event()
        requests: list[str] = []

        async def approve() -> None:
            async for event in session.subscribe(transient=True):
                if isinstance(event, ApprovalNeededEvent):
                    requests.append(event.request_id)
                    needed.set()
                    await session.approvals.allow(event.request_id)
                    return

        approving = asyncio.create_task(approve())
        await asyncio.sleep(0)
        release.set()
        async with asyncio.timeout(5):
            await needed.wait()
            await approving
            await session.wait_until_idle()
        assert len(requests) == 1
        assert session.messages[-1].text == "Published the review"
        results = [message for message in session.messages if isinstance(message, ToolMessage)]
        assert results[-1].text == "Published."


async def test_queued_fork_uses_admission_history_and_rejects_an_overlapping_followup():
    started = asyncio.Event()
    release = asyncio.Event()
    fork_finished = asyncio.Event()
    inherited = []

    async def work(request):
        if request.messages[-1].text == "Hold slot":
            started.set()
            await asyncio.wait_for(release.wait(), 5)
        else:
            inherited.extend(request.messages)
            fork_finished.set()
        yield ModelChunk(text="Child answer")

    commands = [
        _spawn("Hold slot", id="hold"),
        ToolCall(
            "spawn",
            {
                "agent": "review",
                "task": "Check B",
                "fork": True,
            },
            id="queued",
        ),
    ]

    async def drive(request):
        if commands:
            yield ModelChunk(tool_call=commands.pop(0))
        else:
            yield ModelChunk(text="Parent answer")

    parent = Agent(
        model=CallbackModel(drive),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"review": Agent(model=CallbackModel(work))}, max_parallel=1)],
    )
    async with parent.session() as session:
        await session.run("Context at admission")
        await asyncio.wait_for(started.wait(), 2)
        fork = session.children[1]
        assert fork.runtime.activity is ChildActivity.QUEUED
        commands.append(ToolCall("followup", {"child_id": fork.id, "task": "Premature"}))
        later = await session.run("Parent-only later context")
        assert later.tool_calls[0][1].status is ToolStatus.ERROR
        assert "use send" in later.tool_calls[0][1].text
        release.set()
        await asyncio.wait_for(fork_finished.wait(), 2)
        texts = [message.text for message in inherited]
        assert "Context at admission" in texts and texts[-1] == "Check B"
        assert "Parent-only later context" not in texts
        assert [m.tool_call_id for m in inherited if isinstance(m, ToolMessage)] == ["hold"]
