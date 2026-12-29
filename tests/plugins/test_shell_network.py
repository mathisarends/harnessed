import json
from pathlib import Path

import pytest

from harnessed import Agent, ApprovalRules, Approvals, Decision, Session
from harnessed.backends import ProcessResult
from harnessed.errors import CommandTimeout, ConfigError, NetworkUnavailable
from harnessed.events import ApprovalRequestedEvent
from harnessed.models import ApprovalResponse, ShellExecution, ToolResult, ToolStatus
from harnessed.plugins import CustomWorkspace, LocalWorkspace, ShellAction, ShellTools
from harnessed.testing import ScriptedModel, call
from tests._audit import Audit


class OfflineShell:
    def __init__(self, failure: Exception | None = None) -> None:
        self.failure = failure
        self.offline: list[list[str]] = []
        self.online: list[list[str]] = []

    def shell_execution(self, cwd: Path) -> ShellExecution:
        return ShellExecution(environment="test", working_directory=cwd.as_posix(), network="none")

    async def run(
        self, argv: list[str], *, cwd: Path = Path(), timeout_seconds: float = 30.0
    ) -> ProcessResult:
        self.offline.append(argv)
        return ProcessResult(0, "offline", "")

    async def run_with_network(
        self, argv: list[str], *, cwd: Path, timeout_seconds: float
    ) -> ProcessResult:
        if self.failure is not None:
            raise self.failure
        self.online.append(argv)
        return ProcessResult(0, "online", "")


def network_call(*argv: str, reason: str = "Install the dependencies"):
    return call("run_command", argv=list(argv), network=True, reason=reason)


def agent(shell: OfflineShell, approvals: Approvals | None = None, *steps) -> Agent:
    return Agent(
        model=ScriptedModel([*steps, "done"]),
        plugins=[CustomWorkspace(shell=shell), ShellTools(network_on_request=True)],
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
        "network": True,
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
            Approvals(rules=ApprovalRules(allow=[ShellAction.EXECUTE])),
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
            Approvals(rules=ApprovalRules(deny=[ShellAction.EXECUTE])),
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


@pytest.mark.parametrize(
    ("grant_key", "asked"),
    [
        pytest.param(None, ["none", "enabled", "enabled"], id="exact-arguments"),
        pytest.param(lambda call: call.arguments["argv"][0], ["none", "enabled"], id="program"),
    ],
)
async def test_a_grant_for_the_offline_command_does_not_cover_network_access(grant_key, asked):
    shell = OfflineShell()
    requested = []

    def remember(request):
        requested.append(request.execution.network)
        return ApprovalResponse(Decision.ALLOW, remember=True)

    approvals = Approvals(default=Decision.ASK, approver=remember, grant_key=grant_key)
    offline = call("run_command", argv=["uv", "sync"])
    steps = [offline, offline, network_call("uv", "sync"), network_call("uv", "add", "httpx")]
    async with agent(shell, approvals, *steps).session() as session:
        await results(session)
    assert requested == asked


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


@pytest.mark.parametrize("reason", [None, ""])
async def test_a_request_without_a_reason_is_refused_before_anyone_is_asked(reason):
    shell = OfflineShell()
    approvals = Approvals(approver=lambda request: pytest.fail("Asked without a reason"))
    request = call("run_command", argv=["curl"], network=True, reason=reason)
    async with agent(shell, approvals, request).session() as session:
        (receipt,) = await results(session)
    assert receipt.status is ToolStatus.DENIED
    assert "needs a reason" in receipt.text
    assert shell.online == []


@pytest.mark.parametrize("network", ["true", 1, "yes", None])
async def test_a_malformed_network_argument_cannot_skip_the_approval(network):
    shell = OfflineShell()
    request = call("run_command", argv=["curl"], network=network, reason="Download")
    async with agent(shell, None, request).session() as session:
        (receipt,) = await results(session)
    assert receipt.status is ToolStatus.UNAVAILABLE
    assert (shell.offline, shell.online) == ([], [])


async def test_a_command_that_declines_network_access_runs_without_a_question():
    shell = OfflineShell()
    request = call("run_command", argv=["pytest"], network=False)
    async with agent(shell, None, request).session() as session:
        (receipt,) = await results(session)
    assert receipt.status is ToolStatus.OK
    assert (shell.offline, shell.online) == ([["pytest"]], [])


@pytest.mark.parametrize("allowed", [False, True])
async def test_network_arguments_exist_only_when_the_application_allows_requests(allowed):
    model = ScriptedModel([call("run_command", argv=["curl"], network=True, reason="x"), "done"])
    shell = OfflineShell()
    plugins = [CustomWorkspace(shell=shell), ShellTools(network_on_request=allowed)]
    async with Agent(model=model, plugins=plugins).session() as session:
        (receipt,) = await results(session)
    (tool,) = [tool for tool in model.requests[0].tools if tool.name == "run_command"]
    assert ({"network", "reason"} <= set(tool.parameters["properties"])) == allowed
    assert receipt.status is (ToolStatus.UNAVAILABLE if allowed else ToolStatus.ERROR)
    assert (shell.offline, shell.online) == ([], [])


async def test_a_workspace_without_the_capability_fails_at_startup(tmp_path):
    plugins = [LocalWorkspace(root=tmp_path), ShellTools(network_on_request=True)]
    with pytest.raises(ConfigError, match="network_on_request"):
        async with Agent(model=ScriptedModel([]), plugins=plugins).session():
            pytest.fail("Should fail at startup")
