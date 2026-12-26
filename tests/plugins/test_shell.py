import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from pydantic import ValidationError

from harnessed import Agent, ReActLoop
from harnessed.errors import CommandTimeout
from harnessed.models import ToolCall
from harnessed.plugins import CustomWorkspace, LocalWorkspace, ShellTools
from harnessed.shell import LocalShell, ProcessResult, Shell
from harnessed.testing import ScriptedModel
from harnessed.tools import ToolRegistry


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"env": {}}, id="environment"),
        pytest.param({"max_output_bytes": 256}, id="output-limit"),
    ],
)
def test_shell_tools_reject_backend_configuration(options):
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        ShellTools(**options)


async def test_owned_shell_configures_its_local_backend(tmp_path):
    workspace = LocalWorkspace(root=tmp_path, env={"EXPLICIT": "yes"}, max_output_bytes=256)
    shell = ShellTools()
    async with Agent(
        model=ScriptedModel([]),
        plugins=[workspace, shell],
    ).session() as session:
        backend = session.scope[Shell]
        assert isinstance(backend, LocalShell)
        assert backend.options.env == {"EXPLICIT": "yes"}
        assert backend.options.max_output_bytes == 256
        with pytest.raises(TypeError):
            backend.options.env["LATER"] = "yes"


async def test_direct_shell_run_defaults_to_the_workspace_root(tmp_path):
    (tmp_path / "message.txt").write_text("ready", encoding="utf-8")
    shell = LocalShell(root=tmp_path)
    result = await shell.run([sys.executable, "-c", "print(open('message.txt').read())"])
    assert result.returncode == 0
    assert result.stdout.strip() == "ready"


async def test_command_line_must_be_split_into_arguments(tmp_path):
    with pytest.raises(ValidationError, match="valid tuple"):
        await LocalShell().run("echo hello", cwd=tmp_path, timeout_seconds=10)


async def test_capture_is_bounded_before_results_are_created(tmp_path):
    result = await LocalShell(max_output_bytes=4096).run(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.write('x'*4000000); sys.stderr.write('y'*4000000)",
        ],
        cwd=tmp_path,
        timeout_seconds=10,
    )
    assert result.returncode == 0
    assert len(result.stdout) + len(result.stderr) < 4600
    assert "stdout truncated: kept 2048 of 4000000 bytes" in result.stdout
    assert "stderr truncated: kept 2048 of 4000000 bytes" in result.stderr


@asynccontextmanager
async def command_tree(
    root: Path, *, parent_waits: bool, timeout_seconds: float
) -> AsyncIterator[asyncio.Task[ProcessResult]]:
    (root / "child.py").write_text(
        "import time\n"
        "with open('heartbeat', 'a') as stream:\n"
        "    while True:\n"
        "        stream.write('.'); stream.flush(); time.sleep(.02)\n"
    )
    (root / "parent.py").write_text(
        "import subprocess, sys, time\nfrom pathlib import Path\n"
        "subprocess.Popen([sys.executable, '-u', 'child.py'])\n"
        "while not Path('heartbeat').exists(): time.sleep(.01)\n"
        "Path('ready').touch()\n" + ("time.sleep(30)\n" if parent_waits else "")
    )
    task = asyncio.create_task(
        LocalShell().run(
            [sys.executable, "-u", "parent.py"], cwd=root, timeout_seconds=timeout_seconds
        )
    )
    try:
        for _ in range(300):
            if (root / "ready").exists() or task.done():
                break
            await asyncio.sleep(0.01)
        yield task
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def command_outcome(task: asyncio.Task[ProcessResult]) -> object:
    try:
        result = await asyncio.wait_for(task, 4)
    except (asyncio.CancelledError, TimeoutError) as error:
        return type(error)
    return result.returncode


@pytest.mark.parametrize(
    ("parent_waits", "timeout_seconds", "cancel", "outcome"),
    [
        pytest.param(True, 1.5, False, CommandTimeout, id="timeout"),
        pytest.param(True, 10, True, asyncio.CancelledError, id="cancel"),
        pytest.param(False, 10, False, 0, id="parent_exit"),
    ],
)
async def test_descendants_end_with_the_command(
    tmp_path, parent_waits, timeout_seconds, cancel, outcome
):
    async with command_tree(
        tmp_path, parent_waits=parent_waits, timeout_seconds=timeout_seconds
    ) as task:
        if cancel:
            task.cancel()
        assert await command_outcome(task) == outcome
        heartbeat = tmp_path / "heartbeat"
        assert heartbeat.exists(), "Child never started, so tree cleanup was not exercised"
        before = heartbeat.read_bytes()
        # smelt: ignore-next[tests/real-time-wait] -- A stopped process signals nothing to await.
        await asyncio.sleep(0.2)
        assert heartbeat.read_bytes() == before, "Descendant survived its parent command"


async def test_shell_limits_are_schema_visible_and_configured_backends_are_used(tmp_path):
    with pytest.raises(ValidationError):
        await LocalShell().run([sys.executable], cwd=tmp_path, timeout_seconds=601)
    workspace = LocalWorkspace(root=tmp_path)
    shell = ShellTools()
    async with Agent(
        model=ScriptedModel([]),
        plugins=[workspace, shell],
    ).session() as session:
        definition = session.scope[ToolRegistry].definitions[0]
        assert definition.parameters["properties"]["timeout_seconds"]["anyOf"][0]["maximum"] == 600
        result = await session.scope[ToolRegistry].execute(
            ToolCall("run_command", {"argv": [sys.executable, "-c", "raise SystemExit(7)"]})
        )
        assert result.exit_code == 7 and result.is_error


@pytest.mark.parametrize("explicit", [False, True])
async def test_shell_command_deadline_overrides_the_generic_tool_timeout(tmp_path, explicit):
    seen = []

    class Backend:
        async def run(self, argv, *, cwd, timeout_seconds):
            seen.append(timeout_seconds)
            await asyncio.sleep(0.03)
            return ProcessResult(0, "finished", "")

    workspace = CustomWorkspace(shell=Backend())
    shell = ShellTools(tmp_path, timeout_seconds=0.1, max_timeout_seconds=0.2)
    async with Agent(
        model=ScriptedModel([]),
        plugins=[workspace, shell],
        loop=ReActLoop(tool_timeout_seconds=0.01),
    ).session() as session:
        registry = session.scope[ToolRegistry]
        result = await registry.execute(
            ToolCall(
                "run_command", {"argv": ["test"], **({"timeout_seconds": 0.15} if explicit else {})}
            )
        )
        assert not result.is_error and "finished" in result.content
        assert seen == [0.15 if explicit else 0.1]
        result = await registry.execute(
            ToolCall("run_command", {"argv": ["test"], "timeout_seconds": 0.3})
        )
        assert result.is_error and "0.2" in result.content
        assert len(seen) == 1


@pytest.mark.parametrize("maximum", [0.2, 60, 600])
async def test_shell_schema_and_validation_use_each_mounts_timeout_limit(tmp_path, maximum):
    class Backend:
        async def run(self, argv, *, cwd, timeout_seconds):
            return ProcessResult(0, str(timeout_seconds), "")

    workspace = CustomWorkspace(shell=Backend())
    shell = ShellTools(tmp_path, timeout_seconds=min(30, maximum), max_timeout_seconds=maximum)
    app = Agent(
        model=ScriptedModel([]),
        plugins=[workspace, shell],
    )
    async with app.session() as session:
        registry = session.scope[ToolRegistry]
        definition = registry.definitions[0]
        schema = definition.parameters["properties"]["timeout_seconds"]
        assert schema["anyOf"][0]["maximum"] == maximum
        assert schema["default"] is None
        assert session.tools.explain("run_command").name == "run_command"
        accepted = await registry.execute(
            ToolCall("run_command", {"argv": ["test"], "timeout_seconds": maximum})
        )
        assert not accepted.is_error
        rejected = await registry.execute(
            ToolCall("run_command", {"argv": ["test"], "timeout_seconds": maximum + 1})
        )
        assert rejected.is_error and "ValidationError" in rejected.text

    shell_3 = ShellTools()
    async with Agent(
        model=ScriptedModel([]),
        plugins=[LocalWorkspace(root=tmp_path), shell_3],
    ).session() as session:
        schema = (
            session.scope[ToolRegistry].definitions[0].parameters["properties"]["timeout_seconds"]
        )
        assert schema["anyOf"][0]["maximum"] == 600
