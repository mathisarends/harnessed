import asyncio
import sys

import pytest
from pydantic import ValidationError

from harnessed import Agent, ReActLoop
from harnessed.models import ToolCall
from harnessed.plugins import CustomWorkspace, LocalWorkspace, Shell
from harnessed.shell import LocalShell, ProcResult, ShellBackend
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
        Shell(**options)


async def test_owned_shell_configures_its_local_backend(tmp_path):
    workspace = LocalWorkspace(root=tmp_path, env={"EXPLICIT": "yes"}, max_output_bytes=256)
    shell = Shell()
    async with Agent(
        model=ScriptedModel([]),
        plugins=[workspace, shell],
    ).session() as session:
        backend = session.scope[ShellBackend]
        assert isinstance(backend, LocalShell)
        assert backend.options.env == {"EXPLICIT": "yes"}
        assert backend.options.max_output_bytes == 256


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


@pytest.mark.parametrize("end", ["timeout", "cancel", "parent_exit"])
async def test_descendants_end_with_the_command(tmp_path, end):
    (tmp_path / "child.py").write_text(
        "import time\n"
        "with open('heartbeat', 'a') as stream:\n"
        "    while True:\n"
        "        stream.write('.'); stream.flush(); time.sleep(.02)\n"
    )
    (tmp_path / "parent.py").write_text(
        "import subprocess, sys, time\nfrom pathlib import Path\n"
        "subprocess.Popen([sys.executable, '-u', 'child.py'])\n"
        "while not Path('heartbeat').exists(): time.sleep(.01)\n"
        "Path('ready').touch()\n" + ("time.sleep(30)\n" if end != "parent_exit" else "")
    )
    task = asyncio.create_task(
        LocalShell().run(
            [sys.executable, "-u", "parent.py"],
            cwd=tmp_path,
            timeout_seconds=1.5 if end == "timeout" else 10,
        )
    )
    try:
        for _ in range(300):
            if (tmp_path / "ready").exists() or task.done():
                break
            await asyncio.sleep(0.01)
        if end == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 3)
        elif end == "timeout":
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(task, 4)
        else:
            assert (await asyncio.wait_for(task, 3)).returncode == 0
        heartbeat = tmp_path / "heartbeat"
        assert heartbeat.exists(), "Child never started, so tree cleanup was not exercised"
        before = heartbeat.read_bytes()
        # smelt: ignore-next[tests/real-time-wait] -- A stopped process signals nothing to await.
        await asyncio.sleep(0.2)
        assert heartbeat.read_bytes() == before, "Descendant survived its parent command"
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_shell_limits_are_schema_visible_and_configured_backends_are_used(tmp_path):
    with pytest.raises(ValidationError):
        await LocalShell().run([sys.executable], cwd=tmp_path, timeout_seconds=601)
    workspace = LocalWorkspace(root=tmp_path)
    shell = Shell()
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
            return ProcResult(0, "finished", "")

    workspace = CustomWorkspace(shell=Backend())
    shell = Shell(tmp_path, timeout_seconds=0.1, max_timeout_seconds=0.2)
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
            return ProcResult(0, str(timeout_seconds), "")

    workspace = CustomWorkspace(shell=Backend())
    shell = Shell(tmp_path, timeout_seconds=min(30, maximum), max_timeout_seconds=maximum)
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

    shell_3 = Shell()
    async with Agent(
        model=ScriptedModel([]),
        plugins=[LocalWorkspace(root=tmp_path), shell_3],
    ).session() as session:
        schema = (
            session.scope[ToolRegistry].definitions[0].parameters["properties"]["timeout_seconds"]
        )
        assert schema["anyOf"][0]["maximum"] == 600
