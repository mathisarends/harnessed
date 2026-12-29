import asyncio
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from harnessed import Agent, Approvals, Decision
from harnessed.backends import LocalShell, ProcessResult, ProcessState, RunningProcess, Shell
from harnessed.errors import ConfigError
from harnessed.events import InboxAddedEvent
from harnessed.models import ModelChunk, ToolCall, ToolStatus
from harnessed.plugins import BackgroundCommands, CustomWorkspace, LocalWorkspace, ShellTools
from harnessed.testing import CallbackModel, ScriptedModel
from harnessed.tools import ToolRegistry
from tests._audit import Audit
from tests._processes import WatchedProcess, watched_process
from tests._skills import own_tools

_PROCESS_TIMEOUT_SECONDS = 10


@asynccontextmanager
async def running_python(
    shell: LocalShell, cwd: Path, source: str
) -> AsyncIterator[RunningProcess]:
    process = await shell.start(
        [sys.executable, "-u", "-c", source], cwd=cwd, timeout_seconds=_PROCESS_TIMEOUT_SECONDS
    )
    try:
        yield process
    finally:
        await process.terminate()


async def execute(session, name, **arguments):
    return await session.scope[ToolRegistry].execute(ToolCall(name, arguments))


def agent(tmp_path, **options):
    backend = options.pop("backend", None)
    workspace = LocalWorkspace(root=tmp_path) if backend is None else CustomWorkspace(shell=backend)
    return Agent(
        model=ScriptedModel([]),
        plugins=[
            workspace,
            ShellTools(background=options.pop("background", BackgroundCommands()), **options),
        ],
    )


async def start(session, source, **options):
    result = await execute(
        session,
        "run_command",
        wait_seconds=0,
        argv=[sys.executable, "-u", "-c", source],
        **options,
    )
    assert not result.is_error, result.text
    return json.loads(result.text)["command_id"]


async def eventually(predicate):
    async with asyncio.timeout(5):
        for _ in range(500):
            if predicate():
                return
            await asyncio.sleep(0.01)
    raise AssertionError("Condition never became true")


async def test_agent_has_no_shell_tools_by_default():
    async with Agent(model=ScriptedModel([])).session() as session:
        assert own_tools(session.scope[ToolRegistry].definitions) == ()


async def test_default_shell_only_offers_foreground_commands(tmp_path):
    app = Agent(model=ScriptedModel([]), plugins=[LocalWorkspace(root=tmp_path), ShellTools()])
    async with app.session() as session:
        (command,) = own_tools(session.scope[ToolRegistry].definitions)
        assert command.name == "run_command"
        assert "wait_seconds" not in command.parameters["properties"]


async def test_background_option_adds_its_tools_and_instructions_to_the_same_plugin(tmp_path):
    app = agent(tmp_path)
    async with app.session() as session:
        assert {tool.name for tool in own_tools(session.scope[ToolRegistry].definitions)} == {
            "run_command",
            "read_command",
            "write_command",
            "terminate_command",
            "list_commands",
        }
    foreground = str(ShellTools().instructions())
    assert "wait_seconds" not in foreground
    assert "wait_seconds" in str(ShellTools(background=BackgroundCommands()).instructions())


def test_background_timeout_cannot_exceed_shell_maximum():
    with pytest.raises(ValueError, match="background"):
        ShellTools(background=BackgroundCommands(timeout_seconds=60), max_timeout_seconds=30)


@pytest.mark.parametrize(("field", "value"), [("max_commands", 0), ("wait_seconds", -1)])
def test_invalid_background_options_are_rejected(field, value):
    with pytest.raises(ValueError, match=field):
        BackgroundCommands(**{field: value})


async def test_background_timeout_defaults_to_shell_timeout_and_accepts_its_own_default(tmp_path):
    seen = []

    class Recording(LocalShell):
        async def start(self, argv, *, cwd, timeout_seconds):
            seen.append(timeout_seconds)
            return await super().start(argv, cwd=cwd, timeout_seconds=timeout_seconds)

    for options in (
        {"max_timeout_seconds": 90},
        {"background": BackgroundCommands(timeout_seconds=20)},
    ):
        async with agent(tmp_path, backend=Recording(), **options).session() as session:
            await session.pause()
            await start(session, "print('done')")
            await start(session, "print('done')", timeout_seconds=15)
    assert seen == [30, 15, 20, 15]


async def test_background_returns_live_output_and_accepts_stdin(tmp_path):
    async with agent(tmp_path).session() as session:
        await session.pause()
        command_id = await start(
            session,
            "import sys; print('ready'); print('diagnostic', file=sys.stderr); "
            "text=sys.stdin.read(); print('received: ' + text)",
        )
        live = None
        async with asyncio.timeout(5):
            while live is None or "diagnostic" not in live["stderr"]:
                result = await execute(session, "read_command", command_id=command_id)
                live = json.loads(result.text)
                await asyncio.sleep(0.01)
        assert live["state"] == "running"
        assert result.status == ToolStatus.OK
        assert "ready" in live["stdout"]
        listing = await execute(session, "list_commands")
        assert json.loads(listing.text)[0]["command_id"] == command_id
        written = await execute(
            session, "write_command", command_id=command_id, text="Grüße\n", eof=True
        )
        assert not written.is_error
        result = await execute(session, "read_command", command_id=command_id, wait_seconds=5)
        final = json.loads(result.text)
        assert result.status == ToolStatus.OK
        assert final["state"] == "exited" and result.exit_code == 0
        assert "received: Grüße" in final["stdout"]
        assert "diagnostic" in final["stderr"]
        assert (
            json.loads((await execute(session, "read_command", command_id=command_id)).text)
            == final
        )
        closed = await execute(session, "write_command", command_id=command_id, text="again")
        assert closed.is_error
        await eventually(lambda: len(session.inbox.pending) == 1)
        assert command_id in session.inbox.pending[0].content.text


async def test_completion_wakes_idle_agent_once_and_does_not_leak_raw_output(tmp_path):
    completed = asyncio.Event()
    notifications = []

    async def respond(request):
        notifications.append(request.messages[-1].text)
        completed.set()
        yield ModelChunk(text="Acknowledged completion")

    app = Agent(
        model=CallbackModel(respond),
        plugins=[LocalWorkspace(root=tmp_path), ShellTools(background=BackgroundCommands())],
    )
    async with app.session() as session:
        session_audit = Audit(session)
        command_id = await start(session, "print('unreviewed-output')")
        await asyncio.wait_for(completed.wait(), 5)
        await session.wait_until_idle()
        assert len(notifications) == 1
        assert command_id in notifications[0] and '"state": "exited"' in notifications[0]
        assert "unreviewed-output" not in notifications[0]
        assert (
            len([event for event in session_audit.events if isinstance(event, InboxAddedEvent)])
            == 1
        )
        for _ in range(2):
            await execute(session, "read_command", command_id=command_id)
        assert len(notifications) == 1


async def test_completion_arrives_in_next_step_while_agent_keeps_working(tmp_path):
    requests = []
    started = asyncio.Event()

    async def respond(request):
        requests.append(request)
        if len(requests) == 1:
            yield ModelChunk(
                tool_call=ToolCall(
                    "run_command",
                    {
                        "wait_seconds": 0,
                        "argv": [sys.executable, "-c", "print('done')"],
                    },
                )
            )
            return
        if len(requests) == 2:
            started.set()
            await eventually(
                lambda: any(
                    isinstance(e, InboxAddedEvent)
                    and "Background shell command finished" in e.message.text
                    for e in session.events
                )
            )
        yield ModelChunk(text="continued")

    app = Agent(
        model=CallbackModel(respond),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[LocalWorkspace(root=tmp_path), ShellTools(background=BackgroundCommands())],
    )
    async with app.session() as session:
        await asyncio.wait_for(session.run("Run a command and continue"), 10)
        await asyncio.wait_for(started.wait(), 1)
        await session.wait_until_idle()
        assert len(requests) >= 3
        assert any(
            "Background shell command finished" in message.text for message in requests[2].messages
        )


@pytest.mark.parametrize(
    ("source", "timeout_seconds", "status", "state", "exit_code"),
    [
        ("import sys; print('bad'); sys.exit(7)", 10, ToolStatus.ERROR, "exited", 7),
        (
            "import time; print('partial'); time.sleep(30)",
            2.0,
            ToolStatus.TIMEOUT,
            "timed_out",
            None,
        ),
    ],
)
async def test_background_failure_and_timeout_retain_output(
    tmp_path, source, timeout_seconds, status, state, exit_code
):
    async with agent(tmp_path).session() as session:
        await session.pause()
        command_id = await start(session, source, timeout_seconds=timeout_seconds)
        result = await execute(session, "read_command", command_id=command_id, wait_seconds=5)
        snapshot = json.loads(result.text)
        assert result.status == status and result.exit_code == exit_code
        assert snapshot["state"] == state and snapshot["stdout"]
        await eventually(lambda: len(session.inbox.pending) == 1)
        assert state in session.inbox.pending[0].content.text


async def test_launch_failure_notifies_without_retry(tmp_path):
    async with agent(tmp_path).session() as session:
        await session.pause()
        result = await execute(
            session, "run_command", wait_seconds=0, argv=["missing-harnessed-command"]
        )
        command_id = json.loads(result.text)["command_id"]
        result = await execute(session, "read_command", command_id=command_id, wait_seconds=5)
        assert result.status == ToolStatus.ERROR
        snapshot = json.loads(result.text)
        assert snapshot["state"] == "failed" and "FileNotFoundError" in snapshot["error"]
        await eventually(lambda: len(session.inbox.pending) == 1)


async def test_cancelled_or_expired_reads_do_not_cancel_command(tmp_path):
    source = "import sys; print(sys.stdin.read())"
    async with running_python(LocalShell(), tmp_path, source) as process:
        waiter = asyncio.create_task(process.wait())
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(waiter, timeout=5)
        assert process.snapshot().state == ProcessState.RUNNING
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(process.wait(), 0.01)
        await process.write("still alive", eof=True)
        assert (await process.wait()).stdout.strip() == "still alive"


async def start_process_tree(session, child: WatchedProcess) -> str:
    command_id = await start(
        session,
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {child.source!r}]); time.sleep(30)",
    )
    await child.started()
    return command_id


def background_shell_agent(tmp_path) -> Agent:
    return Agent(
        model=ScriptedModel([]),
        plugins=[LocalWorkspace(root=tmp_path), ShellTools(background=BackgroundCommands())],
    )


async def test_terminating_a_background_process_tree_stops_it_and_allows_a_retry(tmp_path):
    async with background_shell_agent(tmp_path).session() as session, watched_process() as child:
        await session.pause()
        command_id = await start_process_tree(session, child)
        result = await execute(session, "terminate_command", command_id=command_id)
        assert result.status == ToolStatus.CANCELLED
        assert json.loads(result.text)["state"] == "cancelled"
        assert (await execute(session, "terminate_command", command_id=command_id)) == result
        retried = await start(session, "print('retry worked')")
        assert retried != command_id
        assert (
            await execute(session, "read_command", command_id=retried, wait_seconds=5)
        ).exit_code == 0
        assert await child.ended()


async def test_closing_the_session_stops_a_background_process_tree(tmp_path):
    async with background_shell_agent(tmp_path).session() as session, watched_process() as child:
        await session.pause()
        await start_process_tree(session, child)
        await session.aclose()
        assert await child.ended()


async def test_unmounting_the_shell_stops_a_background_process_tree(tmp_path):
    app = Agent(model=ScriptedModel([]), plugins=[LocalWorkspace(root=tmp_path)])
    async with app.session() as session, watched_process() as child:
        await session.pause()
        handle = await session.mount(ShellTools(tmp_path, background=BackgroundCommands()))
        await start_process_tree(session, child)
        await handle.aclose()
        assert await child.ended()


async def test_replacing_the_backend_stops_a_background_process_tree_and_forgets_it(tmp_path):
    async with background_shell_agent(tmp_path).session() as session, watched_process() as child:
        await session.pause()
        command_id = await start_process_tree(session, child)
        session.scope.provide(Shell, LocalShell())
        await session.scope.settle()
        stale = await execute(session, "read_command", command_id=command_id)
        assert stale.is_error and "Unknown command_id" in stale.text
        assert await child.ended()


async def test_background_output_is_bounded_while_running(tmp_path):
    source = (
        "import sys; print('x'*1000000); print('y'*1000000, file=sys.stderr); "
        "print('latest diagnostic'); sys.stdin.read()"
    )
    async with running_python(LocalShell(max_output_bytes=256), tmp_path, source) as process:
        await eventually(
            lambda: (
                "stderr truncated" in process.snapshot().stderr
                and "latest diagnostic" in process.snapshot().stdout
            )
        )
        snapshot = process.snapshot()
        assert snapshot.state == ProcessState.RUNNING
        assert len(snapshot.stdout) + len(snapshot.stderr) < 600
        assert "stdout truncated" in snapshot.stdout
        assert "latest diagnostic" in snapshot.stdout


async def test_capacity_and_command_ids_are_scoped_to_each_mount(tmp_path):
    app = agent(tmp_path, background=BackgroundCommands(max_commands=1))
    async with app.session() as first, app.session() as second:
        await first.pause()
        await second.pause()
        command_id = await start(first, "import sys; sys.stdin.read()")
        other = await execute(second, "terminate_command", command_id=command_id)
        assert other.is_error and "Unknown command_id" in other.text
        full = await execute(first, "run_command", wait_seconds=0, argv=["must-not-launch"])
        assert full.is_error and "limit reached" in full.text
        await execute(first, "terminate_command", command_id=command_id)
        await eventually(lambda: len(first.inbox.pending) == 1)
        new_id = await start(first, "print('replacement')")
        assert new_id != command_id
        stale = await execute(first, "read_command", command_id=command_id)
        assert stale.is_error


async def test_run_only_backend_rejects_background_at_startup(tmp_path):
    seen = []

    class RunOnly:
        async def run(self, argv, *, cwd, timeout_seconds):
            seen.append(argv)
            return ProcessResult(0, "foreground", "")

    with pytest.raises(ConfigError, match="supports background commands"):
        async with agent(tmp_path, backend=RunOnly()).session():
            pytest.fail("Background commands need a capable backend")
    app = Agent(
        model=ScriptedModel([]), plugins=[CustomWorkspace(shell=RunOnly()), ShellTools(tmp_path)]
    )
    async with app.session() as session:
        result = await execute(session, "run_command", argv=["test"])
        assert not result.is_error and seen == [["test"]]


async def test_quick_run_does_not_keep_a_handle_or_notify(tmp_path):
    async with agent(tmp_path).session() as session:
        await session.pause()
        result = await execute(session, "run_command", argv=[sys.executable, "-c", "print(42)"])
        assert result.exit_code == 0
        output = json.loads(result.text)
        assert output["stdout"].splitlines() == ["42"]
        assert output["stderr"] == "" and output["returncode"] == 0
        assert "command_id" not in output
        listing = await execute(session, "list_commands")
        assert json.loads(listing.text) == []
        assert not session.inbox.pending


async def test_slow_run_hands_off_one_live_process_and_notifies_once(tmp_path):
    async with agent(
        tmp_path, background=BackgroundCommands(wait_seconds=3, max_commands=1)
    ).session() as session:
        await session.pause()
        source = "print('half done'); print(input())"
        result = await execute(
            session, "run_command", argv=[sys.executable, "-S", "-u", "-c", source]
        )
        live = json.loads(result.text)
        assert live["state"] == "running" and "half done" in live["stdout"]
        command_id = live["command_id"]
        blocked = await execute(session, "run_command", argv=[sys.executable, "-c", "print(42)"])
        assert blocked.is_error and "limit" in blocked.text
        await execute(session, "write_command", command_id=command_id, text="done\n")
        result = await execute(session, "read_command", command_id=command_id, wait_seconds=5)
        assert result.exit_code == 0 and json.loads(result.text)["stdout"].splitlines() == [
            "half done",
            "done",
        ]
        await eventually(lambda: len(session.inbox.pending) == 1)
        assert command_id in session.inbox.pending[0].content.text


async def test_cancelling_a_command_during_its_initial_wait_stops_and_forgets_it(tmp_path):
    options = BackgroundCommands(wait_seconds=30)
    async with (
        agent(tmp_path, background=options).session() as session,
        watched_process() as child,
    ):
        await session.pause()
        running = asyncio.create_task(
            execute(session, "run_command", argv=[sys.executable, "-c", child.source])
        )
        await child.started()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, timeout=5)
        assert await child.ended()
        listing = await execute(session, "list_commands")
        assert json.loads(listing.text) == []
        assert not session.inbox.pending


async def test_a_timeout_during_the_initial_wait_keeps_the_handle_without_notifying(tmp_path):
    async with agent(tmp_path, background=BackgroundCommands(wait_seconds=30)).session() as session:
        await session.pause()
        source = "import time; print('partial'); time.sleep(30)"
        result = await execute(
            session,
            "run_command",
            argv=[sys.executable, "-S", "-u", "-c", source],
            timeout_seconds=3,
        )
        output = json.loads(result.text)
        assert result.status == ToolStatus.TIMEOUT
        assert output["state"] == "timed_out" and "partial" in output["stdout"]
        assert (
            await execute(session, "read_command", command_id=output["command_id"])
        ).text == result.text
        assert not session.inbox.pending


async def test_foreground_timeout_keeps_stdout_and_stderr(tmp_path):
    app = Agent(model=ScriptedModel([]), plugins=[LocalWorkspace(root=tmp_path), ShellTools()])
    async with app.session() as session:
        source = "import time,sys; print('half'); print('err',file=sys.stderr); time.sleep(20)"
        result = await execute(
            session,
            "run_command",
            argv=[sys.executable, "-S", "-u", "-c", source],
            timeout_seconds=3,
        )
        assert result.status == ToolStatus.TIMEOUT
        output = json.loads(result.text)
        assert output["state"] == "timed_out"
        assert "half" in output["stdout"] and "err" in output["stderr"]
