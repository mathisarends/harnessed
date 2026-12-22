import json
from pathlib import Path

import pytest

from harnessed import Agent, ApprovalRules, Approvals, Decision, Session
from harnessed.errors import CommandTimeout, ConfigError, NetworkUnavailable
from harnessed.events import ApprovalRequestedEvent
from harnessed.models import ApprovalResponse, ShellExecution, ToolResult, ToolStatus
from harnessed.plugins import CustomWorkspace, LocalWorkspace, Shell, ShellAction
from harnessed.shell import ProcResult
from harnessed.testing import ScriptedModel, call
from tests._audit import Audit


class OfflineShell:
    def __init__(self, failure: Exception | None = None) -> None:
        self.failure = failure
        self.offline: list[list[str]] = []
        self.online: list[list[str]] = []

    def shell_execution(self, cwd: Path) -> ShellExecution:
        return ShellExecution(environment="test", working_directory=cwd.as_posix(), network="none")

    async def run(self, argv: list[str], *, cwd: Path, timeout_seconds: float) -> ProcResult:
        self.offline.append(argv)
        return ProcResult(0, "offline", "")

    async def run_with_network(
        self, argv: list[str], *, cwd: Path, timeout_seconds: float
    ) -> ProcResult:
        if self.failure is not None:
            raise self.failure
        self.online.append(argv)
        return ProcResult(0, "online", "")


def network_call(*argv: str, reason: str = "Install the dependencies"):
    return call("run_command_with_network", reason=reason, argv=list(argv))


def agent(shell: OfflineShell, approvals: Approvals | None = None, *steps) -> Agent:
    return Agent(
        model=ScriptedModel([*steps, "done"]),
        plugins=[CustomWorkspace(shell=shell), Shell(network_on_request=True)],
        approvals=approvals,
    )


async def results(session: Session) -> list[ToolResult]:
    result = await session.run("go")
    return [receipt for _, receipt in result.tool_calls]


async def test_a_request_shows_the_command_the_access_and_the_reason_and_runs_once():
    shell = OfflineShell()
    approvals = Approvals(approver=lambda request: Decision.ALLOW)
    steps = [network_call("uv", "sync"), call("run_command", argv=["uv", "run", "pytest"])]
    async with agent(shell, approvals, *steps).session() as session:
        audit = Audit(session)
        assert [receipt.status for receipt in await results(session)] == [ToolStatus.OK] * 2
    (request,) = [event for event in audit.events if isinstance(event, ApprovalRequestedEvent)]
    assert request.call.arguments == {
        "argv": ("uv", "sync"),
        "reason": "Install the dependencies",
    }
    assert isinstance(request.execution, ShellExecution)
    assert request.execution.network == "enabled"
    assert shell.online == [["uv", "sync"]]
    assert shell.offline == [["uv", "run", "pytest"]]


@pytest.mark.parametrize(
    "approvals",
    [
        pytest.param(None, id="default"),
        pytest.param(Approvals(default=Decision.ALLOW), id="allow-all"),
        pytest.param(
            Approvals(rules=ApprovalRules(allow=[ShellAction.EXECUTE_WITH_NETWORK])),
            id="explicit-allow",
        ),
    ],
)
async def test_without_a_responder_nothing_gets_network_access(approvals):
    shell = OfflineShell()
    async with agent(shell, approvals, network_call("curl")).session() as session:
        (receipt,) = await results(session)
    assert receipt.status is ToolStatus.UNAVAILABLE
    assert shell.online == []


@pytest.mark.parametrize(
    ("approvals", "message"),
    [
        pytest.param(
            Approvals(approver=lambda request: Decision.DENY),
            "User declined this action",
            id="person",
        ),
        pytest.param(
            Approvals(rules=ApprovalRules(allow=[ShellAction.EXECUTE])),
            "Denied by policy",
            id="policy",
        ),
    ],
)
async def test_the_model_learns_that_a_request_was_denied(approvals, message):
    shell = OfflineShell()
    async with agent(shell, approvals, network_call("curl")).session() as session:
        (receipt,) = await results(session)
    assert receipt.status is ToolStatus.DENIED
    assert receipt.text == message
    assert shell.online == []


async def test_a_grant_for_the_offline_command_does_not_cover_network_access():
    shell = OfflineShell()
    requested = []

    def remember(request):
        requested.append(request.call.name)
        return ApprovalResponse(Decision.ALLOW, remember=True)

    approvals = Approvals(default=Decision.ASK, approver=remember)
    offline = call("run_command", argv=["uv", "sync"])
    steps = [offline, offline, network_call("uv", "sync"), network_call("uv", "add", "httpx")]
    async with agent(shell, approvals, *steps).session() as session:
        await results(session)
    assert requested == ["run_command", "run_command_with_network", "run_command_with_network"]


async def test_the_model_reads_why_an_approved_command_did_not_start():
    shell = OfflineShell(NetworkUnavailable("Stop the running server first; nothing ran"))
    approvals = Approvals(approver=lambda request: Decision.ALLOW)
    async with agent(shell, approvals, network_call("curl")).session() as session:
        (receipt,) = await results(session)
    assert receipt.status is ToolStatus.ERROR
    assert receipt.text == "Stop the running server first; nothing ran"


async def test_a_timeout_keeps_the_output_of_the_command():
    shell = OfflineShell(CommandTimeout("too slow", stdout="partial"))
    approvals = Approvals(approver=lambda request: Decision.ALLOW)
    async with agent(shell, approvals, network_call("curl")).session() as session:
        (receipt,) = await results(session)
    assert receipt.status is ToolStatus.TIMEOUT
    assert json.loads(receipt.text)["stdout"] == "partial"


async def test_the_tool_is_offered_only_when_the_application_allows_requests():
    model = ScriptedModel(["done"])
    plugins = [CustomWorkspace(shell=OfflineShell()), Shell()]
    async with Agent(model=model, plugins=plugins).session() as session:
        await session.run("go")
    assert "run_command_with_network" not in {tool.name for tool in model.requests[0].tools}


async def test_a_workspace_without_the_capability_fails_at_startup(tmp_path):
    plugins = [LocalWorkspace(root=tmp_path), Shell(network_on_request=True)]
    with pytest.raises(ConfigError, match="network_on_request"):
        async with Agent(model=ScriptedModel([]), plugins=plugins).session():
            pytest.fail("Should fail at startup")
