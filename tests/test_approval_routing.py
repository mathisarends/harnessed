import asyncio
from pathlib import Path

import pytest

from harnessed import (
    Agent,
    ApprovalRules,
    Approvals,
    AutoReview,
    Decision,
    Inject,
    Plugin,
    ToolContext,
    tool,
)
from harnessed.backends import ProcessResult
from harnessed.errors import ApprovalUnavailable
from harnessed.events import ApprovalNeededEvent, ApprovalRequestedEvent, ApprovalResolvedEvent
from harnessed.hooks import RequestApproval, ToolPolicy
from harnessed.models import (
    ApprovalResponse,
    ApprovalSource,
    FilesystemExecution,
    RiskLevel,
    ShellExecution,
    ToolCall,
    ToolStatus,
    UserAuthorization,
)
from harnessed.plugins import (
    CustomWorkspace,
    FileTools,
    LocalWorkspace,
    ShellAction,
    ShellTools,
    SubagentAction,
)
from harnessed.testing import ScriptedModel, call
from harnessed.tools.references import action_identity
from tests._audit import roundtrip
from tests._commits import CommitRecorder

_DEADLINE_SECONDS = 5


class Publication(Plugin):
    @tool
    def publish(self, revision: str) -> str:
        return revision

    @tool
    async def confirm(self, context: Inject[ToolContext]) -> str:
        return "published" if await context.approve("Confirm publication", human=True) else "held"


class RecordingBackend:
    def __init__(self) -> None:
        self.commands: list[list[str]] = []

    async def run(
        self, argv: list[str], *, cwd: Path = Path(), timeout_seconds: float = 30.0
    ) -> ProcessResult:
        self.commands.append(argv)
        return ProcessResult(0, "ok", "")


@pytest.mark.parametrize(
    ("action", "identity"),
    [
        (ShellAction.EXECUTE, "harnessed.plugins.shell:ShellAction:execute"),
        (SubagentAction.DELEGATE, "harnessed.plugins.subagents:SubagentAction:delegate"),
    ],
)
def test_moving_a_tool_preserves_its_saved_approval_identity(action, identity):
    assert action_identity(action) == identity


async def test_file_grant_from_before_the_action_rename_still_requires_the_same_path(tmp_path):
    store = CommitRecorder(documents=True)
    questions = []

    def remember(request):
        questions.append(request.call.arguments["path"])
        return request.allow(remember=True)

    approvals = Approvals(default=Decision.ASK, approver=remember)
    previous = Agent(model=ScriptedModel([]), approvals=approvals)
    async with previous.session(id="files", store=store) as session:
        await session.approvals.request(
            ToolCall("read_file", {"path": "report"}),
            "Read report",
            identity="harnessed.plugins.filesystem:FilesystemAction:read",
            execution=FilesystemExecution(
                environment="local", workspace_root=str(tmp_path.resolve())
            ),
        )
    (tmp_path / "report").write_text("first")
    (tmp_path / "notes").write_text("second")
    model = ScriptedModel(
        [call(FileTools.read_file, path="report"), call(FileTools.read_file, path="notes"), "done"]
    )
    agent = Agent(model=model, plugins=[LocalWorkspace(tmp_path), FileTools()], approvals=approvals)
    async with agent.session(id="files", store=store) as session:
        result = await session.run("Read both files")
        assert [output.status for _, output in result.tool_calls] == [ToolStatus.OK, ToolStatus.OK]
        assert questions == ["report", "notes"]


async def test_remembered_shell_permission_covers_only_the_same_arguments():
    backend = RecordingBackend()
    model = ScriptedModel(
        [
            call(ShellTools.run_command, argv=["git", "status"]),
            call(ShellTools.run_command, argv=["git", "status"]),
            call(ShellTools.run_command, argv=["git", "fetch"]),
            "done",
        ]
    )
    reviews = ScriptedModel(
        [
            call("final_answer", decision="ask", reason="Confirm status"),
            call("final_answer", decision="deny", reason="Local only"),
        ]
    )
    agent = Agent(
        model=model,
        plugins=[CustomWorkspace(shell=backend), ShellTools()],
        approvals=Approvals(
            rules=ApprovalRules(ask=[ShellAction.EXECUTE]),
            reviewer=AutoReview(model=reviews, instructions="Keep it local"),
            approver=lambda request: request.allow(remember=True),
        ),
    )
    result = await agent.run("Check status twice")
    assert backend.commands == [["git", "status"], ["git", "status"]]
    assert len(reviews.requests) == 2
    assert result.tool_calls[-1][1].status is ToolStatus.DENIED
    requests = [event for event in result.events if isinstance(event, ApprovalRequestedEvent)]
    assert requests[1].grant_id == requests[0].request_id
    assert requests[2].grant_id is None


@pytest.mark.parametrize(
    ("custom", "question_count"),
    [
        pytest.param(False, 3, id="grant-per-arguments"),
        pytest.param(True, 2, id="grant-per-custom-key"),
    ],
)
async def test_grant_key_never_discards_the_execution_target(custom, question_count):
    questions = []

    def answer(request):
        questions.append(request)
        return request.allow(remember=True)

    def group_reads(action):
        return "read" if action.name == "read" else None

    approvals = Approvals(approver=answer, grant_key=group_reads if custom else None)
    async with Agent(model=ScriptedModel([]), approvals=approvals).session() as session:
        for directory, name in [("/one", "a"), ("/one", "b"), ("/two", "b")]:
            await session.approvals.request(
                ToolCall("read", {"name": name}),
                "read",
                execution=ShellExecution(environment="demo", working_directory=directory),
            )
        assert len(session.approvals.grants) == len(questions)
    assert len(questions) == question_count


async def test_human_request_ignores_an_existing_grant_and_cannot_create_one():
    def respond(request):
        if request.human:
            return request.deny()
        return request.allow(remember=True)

    async with Agent(
        model=ScriptedModel([]), approvals=Approvals(approver=respond)
    ).session() as session:
        request = session.approvals.request
        assert await request(ToolCall("publish"), "publish") is Decision.ALLOW
        assert await request(ToolCall("publish"), "publish", human=True) is Decision.DENY
        assert len(session.approvals.grants) == 1
        async with session.mount(Approvals(approver=lambda req: req.allow(remember=True))):
            with pytest.raises(ApprovalUnavailable, match="one-off"):
                await request(ToolCall("upload"), "upload", human=True)
            assert len(session.approvals.grants) == 1


@pytest.mark.parametrize(
    "in_tool,status,text",
    [(False, ToolStatus.DENIED, "User declined this action"), (True, ToolStatus.OK, "held")],
)
async def test_human_confirmation_uses_live_ui_even_with_automatic_hooks(in_tool, status, text):
    reviews = ScriptedModel([])
    approvals = Approvals(
        rules=ApprovalRules(human=[Publication.publish]),
        reviewer=AutoReview(model=reviews),
        guard=lambda plan: Decision.ALLOW,
    )
    action = call(Publication.confirm) if in_tool else call(Publication.publish, revision="42")
    agent = Agent(
        model=ScriptedModel([action, "done"]), plugins=[Publication()], approvals=approvals
    )
    async with asyncio.timeout(_DEADLINE_SECONDS), agent.session() as session:
        session.scope.on(RequestApproval, lambda event: Decision.ALLOW)
        if not in_tool:
            session.scope.on(ToolPolicy, lambda event, next_: Decision.ASK)
        questions = []
        async with session.stream("Publish") as stream:
            async for event in stream:
                if isinstance(event, ApprovalNeededEvent):
                    questions.append(event.request_id)
                    assert event.human
                    with pytest.raises(ValueError, match="cannot be remembered"):
                        await session.approvals.allow(event.request_id, remember=True)
                    await session.approvals.deny(event.request_id)
            result = await stream.result()
        assert not session.approvals.grants
    assert len(questions) == 1
    ((_, output),) = result.tool_calls
    assert output.status is status
    assert output.text == text
    assert not reviews.requests


async def test_guard_restricts_explicit_rules_without_weakening_them():
    def guard(plan):
        assert plan.tool is not None
        return Decision.DENY if plan.call.arguments["revision"] == "1" else Decision.HUMAN

    reviews = ScriptedModel([])
    agent = Agent(
        model=ScriptedModel(
            [call(Publication.publish, revision=str(i)) for i in (1, 2)] + ["done"]
        ),
        approvals=Approvals(
            rules=ApprovalRules(ask=[Publication.publish]),
            guard=guard,
            reviewer=AutoReview(model=reviews),
        ),
        plugins=[Publication()],
    )
    result = await agent.run("Publish")
    assert [r.status for _, r in result.tool_calls] == [ToolStatus.DENIED, ToolStatus.UNAVAILABLE]
    assert not reviews.requests


async def publish_decision(request) -> object:
    try:
        return await request(ToolCall("publish"), "publish")
    except ApprovalUnavailable as error:
        return type(error)


@pytest.mark.parametrize(
    ("replace_reviewer", "replaced_decision"),
    [(False, ApprovalUnavailable), (True, Decision.DENY)],
)
async def test_replacing_policy_removes_old_responders_and_restores_them_on_unmount(
    replace_reviewer, replaced_decision
):
    model = ScriptedModel([call("final_answer", decision="allow", reason="original")])
    original = Approvals(approver=lambda req: req.allow())
    replacement = Approvals()
    if replace_reviewer:
        original = Approvals(reviewer=AutoReview(model=model, instructions="Original"))
        replacement = Approvals(approver=lambda req: req.deny())
    async with Agent(model=ScriptedModel([]), approvals=original).session() as session:
        request = session.approvals.request
        async with session.mount(replacement):
            assert await publish_decision(request) is replaced_decision
            assert not model.requests
        assert await request(ToolCall("publish"), "publish") is Decision.ALLOW


async def test_risk_ceiling_carries_the_assessment_to_the_ui_and_durable_resolution():
    reviews = ScriptedModel(
        [call("final_answer", risk="medium", authorization="explicit", reason="Bounded change")]
    )
    agent = Agent(
        model=ScriptedModel([call(Publication.publish, revision="42"), "done"]),
        approvals=Approvals(
            default=Decision.ASK,
            reviewer=AutoReview(model=reviews, max_risk=RiskLevel.LOW),
        ),
        plugins=[Publication()],
    )
    questions = []
    async with (
        asyncio.timeout(_DEADLINE_SECONDS),
        agent.session() as session,
        session.stream("Publish revision 42") as stream,
    ):
        async for event in stream:
            if isinstance(event, ApprovalNeededEvent):
                questions.append(event)
                await session.approvals.allow(event.request_id)
        result = await stream.result()
    resolved = next(event for event in result.events if isinstance(event, ApprovalResolvedEvent))
    assert resolved.source is ApprovalSource.USER
    assert resolved.decision is Decision.ALLOW
    assert questions[0].human and questions[0].review == resolved.review
    assert resolved.review.decision is Decision.HUMAN
    assert resolved.review.reason == "Bounded change"
    assert resolved.review.risk is RiskLevel.MEDIUM
    assert resolved.review.authorization is UserAuthorization.EXPLICIT
    assert roundtrip(resolved) == resolved


def test_human_is_a_requirement_and_never_a_final_answer():
    with pytest.raises(ValueError, match="ALLOW or DENY"):
        ApprovalResponse(Decision.HUMAN)
    with pytest.raises(ValueError, match="structured"):
        AutoReview(model=ScriptedModel([]), instructions="review", max_risk=RiskLevel.LOW)


async def test_restored_grant_matches_the_original_target_and_arguments_only():
    reviews = ScriptedModel(
        [
            call("final_answer", decision="ask", reason="Confirm the report"),
            call("final_answer", decision="deny", reason="Different report"),
        ]
    )
    store = CommitRecorder(documents=True)
    agent = Agent(
        model=ScriptedModel([]),
        approvals=Approvals(
            reviewer=AutoReview(model=reviews, instructions="Review reports"),
            approver=lambda req: req.allow(remember=True),
        ),
    )
    async with agent.session(id="reports", store=store) as session:
        await session.approvals.request(ToolCall("report", {"id": 1, "format": "text"}), "Report")
    async with agent.session(id="reports", store=store) as restored:
        (grant,) = restored.approvals.grants
        assert grant.review is not None and grant.review.reason == "Confirm the report"
        same = await restored.approvals.request(
            ToolCall("report", {"format": "text", "id": 1}), "Report"
        )
        other = await restored.approvals.request(
            ToolCall("report", {"format": "text", "id": 2}), "Report"
        )
        assert same is Decision.ALLOW and other is Decision.DENY
    assert len(reviews.requests) == 2


async def test_shell_grant_without_backend_metadata_stays_with_its_activation():
    backend = RecordingBackend()
    questions = []

    def answer(request):
        questions.append(request)
        return request.allow(remember=True)

    agent = Agent(
        model=ScriptedModel([call(ShellTools.run_command, argv=["pwd"]), "ok"] * 2),
        plugins=[CustomWorkspace(shell=backend)],
        approvals=Approvals(default=Decision.ASK, approver=answer),
    )
    async with agent.session() as session:
        for directory in ("first", "second"):
            async with session.mount(ShellTools(cwd=directory)):
                await session.run("Check working directory")
    assert len(questions) == 2
    assert backend.commands == [["pwd"], ["pwd"]]


async def test_in_flight_review_keeps_the_approver_from_its_own_policy():
    started = asyncio.Event()
    release = asyncio.Event()

    class DeferredReview:
        async def review(self, request):
            started.set()
            await release.wait()

    original = Approvals(reviewer=DeferredReview(), approver=lambda req: req.deny())
    replacement = Approvals(approver=lambda req: req.allow())
    agent = Agent(model=ScriptedModel([]), approvals=original)
    async with asyncio.timeout(_DEADLINE_SECONDS), agent.session() as session:
        pending = asyncio.create_task(session.approvals.request(ToolCall("read"), "Read"))
        await started.wait()
        async with session.mount(replacement):
            release.set()
            assert await pending is Decision.DENY
            assert await session.approvals.request(ToolCall("read"), "Read") is Decision.ALLOW
