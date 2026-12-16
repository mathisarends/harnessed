import asyncio
from collections.abc import AsyncIterator

from pydantic import BaseModel

from harnessed import ActiveTurn, Agent, Approvals, Plugin, ReActLoop, needs, tool
from harnessed.events import ApprovalRequestedEvent, RecordedEvent
from harnessed.models import (
    ApprovalResponse,
    Decision,
    ModelChunk,
    ModelRequest,
    ToolCall,
    ToolMessage,
)
from harnessed.plugins import Subagents
from harnessed.sessions import ApprovalGrant, ParentLink, PendingApproval, TurnStart
from harnessed.sessions.hooks import SessionAppended
from harnessed.sessions.log import SessionLog
from harnessed.testing import CallbackModel, ScriptedModel, call
from tests._commits import CommitRecorder
from tests._crashes import WAIT_SECONDS, CrashingStore, finish

_SCOPE = "tool-policy"

recorded_starts: list[TurnStart] = []
recorded_parents: list[ParentLink | None] = []


class Verdict(BaseModel):
    approved: bool


class RecordedStarts(ReActLoop):
    """Keep what ``turn.start()`` returns to the loop."""

    async def run_turn(self, turn: ActiveTurn) -> None:
        recorded_starts.append(await turn.start())
        await super().run_turn(turn)


class Notes(Plugin):
    @tool
    async def note(self) -> str:
        return "noted"


class Mail(Plugin):
    @tool
    async def send(self, to: str) -> str:
        return f"sent to {to}"


class Witness(Plugin, needs=(SessionLog,)):
    log = needs(SessionLog)

    @tool(readonly=True, description="Report where this session came from.")
    async def witness(self) -> str:
        recorded_parents.append(self.log.parent)
        return "seen"


class Remember:
    async def ask(self, request: ApprovalRequestedEvent) -> ApprovalResponse:
        return ApprovalResponse(Decision.ALLOW, remember=True)


def _appended(session) -> list[RecordedEvent]:
    events: list[RecordedEvent] = []
    session.scope.on(SessionAppended, lambda appended: events.append(appended.event))
    return events


async def test_a_top_level_session_has_no_parent_before_and_after_reopening():
    store = CommitRecorder()
    agent = Agent(model=ScriptedModel(["Hello"]))
    async with agent.session(id="case", store=store) as session:
        await session.run("Hi")
        assert session.parent is None
    async with agent.session(id="case", store=store) as session:
        assert session.parent is None


async def test_a_child_reads_the_same_parent_link_while_it_runs_and_after_reopening():
    recorded_parents.clear()
    store = CommitRecorder()
    child = Agent(model=ScriptedModel([call("witness"), "Child answer"]), plugins=[Witness()])
    delegation = ToolCall("delegate", {"agent": "review", "task": "Review the change"})
    parent = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=delegation)], "Parent answer"]),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"review": child})],
    )
    async with parent.session(id="parent", store=store) as session:
        await session.run("Delegate the review")
        run = session.children[0].latest
    (live,) = recorded_parents
    assert isinstance(live, ParentLink)
    assert (live.session_id, live.turn_id, live.call_id) == ("parent", run.turn_id, run.call_id)
    assert (live.agent, live.depth) == ("review", 1)
    async with Agent(model=ScriptedModel([])).session(id=run.id, store=store) as reopened:
        assert reopened.parent == live


async def test_the_open_turn_reads_the_same_start_while_it_runs_and_after_reopening():
    recorded_starts.clear()
    store, asked = CrashingStore(), asyncio.Event()

    async def respond(request: ModelRequest) -> AsyncIterator[ModelChunk]:
        if isinstance(request.messages[-1], ToolMessage):
            asked.set()
            await asyncio.Event().wait()
        yield ModelChunk(tool_call=ToolCall("note"))

    first = Agent(model=CallbackModel(respond), loop=RecordedStarts(), plugins=[Notes()])
    async with first.session(id="case", store=store) as session:
        await session.submit("Decide", output=Verdict, max_steps=5)
        await asyncio.wait_for(asked.wait(), WAIT_SECONDS)
        live = session.turns[-1].start
        store.die()
    store.restart()
    assert recorded_starts == [live]
    assert live.output_type == f"{__name__}:{Verdict.__qualname__}"
    assert live.limits.max_steps == 5
    assert live.input_id is not None

    answer = [ModelChunk(tool_call=ToolCall("final_answer", {"approved": True}))]
    second = Agent(model=ScriptedModel([answer]), loop=RecordedStarts(), plugins=[Notes()])
    async with second.session(id="case", store=store, restore_outputs=[Verdict]) as session:
        appended = _appended(session)
        assert session.turns[-1].start == live
        assert session.parent is None
        assert session.approvals.pending == ()
        assert appended == []
        await finish(session)
    assert recorded_starts == [live, live]


async def test_a_remembered_grant_reads_the_same_before_and_after_reopening():
    store = CommitRecorder()
    agent = Agent(model=ScriptedModel([]))
    deploy = ToolCall("deploy", {"target": "production"}, id="call-1")
    async with agent.session(id="case", store=store) as session:
        await session.approvals.request(deploy, "Deploy the release?", approver=Remember())
        (live,) = session.approvals.grants
        assert session.approvals.grant_for("deploy", scope=_SCOPE) == live
    assert isinstance(live, ApprovalGrant)
    assert (live.tool, live.scope, live.call_id) == ("deploy", _SCOPE, "call-1")
    assert live.reason == "Deploy the release?"

    async with agent.session(id="case", store=store) as session:
        appended = _appended(session)
        assert session.approvals.grants == (live,)
        assert session.approvals.grant_for("deploy", scope=_SCOPE) == live
        assert session.approvals.grant_for("deploy", scope="other") is None
        assert appended == []
        allowed = await session.approvals.request(deploy, "Deploy the release?")
        assert allowed is Decision.ALLOW
        await session.approvals.revoke(live.request_id)
        assert session.approvals.grants == ()
        assert session.approvals.grant_for("deploy", scope=_SCOPE) is None


async def test_a_waiting_approval_reads_as_a_pending_record():
    asked = asyncio.Event()

    async def wait_forever(request: ApprovalRequestedEvent) -> ApprovalResponse:
        asked.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    agent = Agent(
        model=ScriptedModel([call("send", to="ana")]),
        approvals=Approvals(ask=[Mail.send], approver=wait_forever),
        plugins=[Mail()],
    )
    async with agent.session() as session:
        await session.submit("Mail Ana")
        await asyncio.wait_for(asked.wait(), WAIT_SECONDS)
        appended = _appended(session)
        (pending,) = session.approvals.pending
        assert appended == []
        await session.abort()
    assert isinstance(pending, PendingApproval)
    assert (pending.call.name, pending.call.arguments) == ("send", {"to": "ana"})
    assert (pending.scope, pending.human, pending.grant_id) == (_SCOPE, False, None)
