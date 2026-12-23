import os
from pathlib import Path
from typing import override

import pytest
from pydantic import ValidationError

from harnessed import Agent, Approvals, Decision, Executable, Plugin
from harnessed.errors import (
    DeclarationError,
    ExecutableError,
    PluginConflict,
    PluginDependencyError,
)
from harnessed.experimental import Extensions
from harnessed.filesystem import LocalFilesystem
from harnessed.integrations.sandbox import Sandbox, Workspace
from harnessed.models import ModelRequest, Role
from harnessed.plugins import CustomWorkspace, LocalWorkspace
from harnessed.shell import ProcessResult
from harnessed.testing import ScriptedModel, call

TUBE = """from harnessed import Executable, Plugin, tool


class Tube(Plugin):
    def executables(self):
        return [Executable("yt-dlp", install="install yt-dlp==1")]

    @tool(description="Report the version.")
    async def tube(self) -> str:
        return "one"
"""


class Machine:
    def __init__(self, *commands):
        self.commands = set(commands)
        self.lines = []

    async def start(self, config):
        self.filesystem = LocalFilesystem(config.workspace.path)
        self.shell = self

    async def run(self, argv, *, cwd, timeout_seconds):
        assert argv[:2] == ["sh", "-c"] and cwd == Path()
        script, *arguments = argv[2:]
        if arguments:
            return ProcessResult(0 if arguments[1] in self.commands else 1, "", "")
        self.lines.append(script)
        match script.split():
            case ["install", package]:
                self.commands.add(package.partition("==")[0])
                return ProcessResult(0, "", "")
            case ["hang", *_]:
                raise TimeoutError
            case ["quiet", *_]:
                return ProcessResult(0, "", "")
            case _:
                return ProcessResult(2, "resolving", "no such package")

    async def aclose(self):
        pass


class Programs(Plugin):
    def __init__(self, *items):
        super().__init__()
        self.items = items

    @override
    def executables(self):
        return self.items


def sandbox(root, machine):
    return Sandbox(backend=lambda: machine, workspace=Workspace.copy_from(root))


def agent(*plugins, model=None):
    return Agent(
        model=ScriptedModel([]) if model is None else model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=list(plugins),
    )


def tool_results(request: ModelRequest) -> list[str]:
    return [message.text for message in request.messages if message.type is Role.TOOL]


async def test_a_sandbox_installs_missing_executables_before_setup(tmp_path):
    machine = Machine("ffmpeg")
    seen = []

    class Tube(Programs):
        async def setup(self, scope):
            seen.append(tuple(machine.lines))

    download = Executable("yt-dlp", install="install yt-dlp")
    tube = Tube(Executable("ffmpeg", install="install ffmpeg"), download, Executable("yt-dlp"))
    async with agent(tube, sandbox(tmp_path, machine)).session() as session:
        assert seen == [("install yt-dlp",)]
        async with session.mount(Tube(download)):
            assert seen == [("install yt-dlp",)] * 2


async def test_two_plugins_cannot_install_one_executable_differently(tmp_path):
    machine = Machine()
    first = Programs(Executable("yt-dlp", install="install yt-dlp==1"))
    second = Programs(Executable("yt-dlp", install="install yt-dlp==2"))
    async with agent(sandbox(tmp_path, machine)).session() as session:
        async with session.mount(first):
            with pytest.raises(PluginConflict, match="Another plugin installs 'yt-dlp'"):
                await session.mount(second)
            assert machine.lines == ["install yt-dlp==1"]
        await session.mount(second)
        assert machine.lines == ["install yt-dlp==1", "install yt-dlp==2"]


@pytest.mark.parametrize(
    ("executable", "message"),
    [
        pytest.param(
            Executable("tool"), "'tool' is missing and has no install line", id="undeclared"
        ),
        pytest.param(
            Executable("tool", install="fetch tool"),
            "failed with exit code 2: fetch tool\nresolving\nno such package",
            id="failed",
        ),
        pytest.param(
            Executable("tool", install="quiet tool"), "still missing after: quiet tool", id="path"
        ),
        pytest.param(
            Executable("tool", install="hang tool"), "did not finish within", id="timeout"
        ),
    ],
)
async def test_an_executable_that_stays_missing_keeps_the_plugin_from_starting(
    tmp_path, executable, message
):
    async with agent(sandbox(tmp_path, Machine())).session() as session:
        with pytest.raises(ExecutableError, match=message):
            await session.mount(Programs(executable))


@pytest.mark.parametrize("isolated", [True, False])
async def test_other_workspaces_check_executables_and_never_install_them(tmp_path, isolated):
    present = tmp_path / ("present.exe" if os.name == "nt" else "present")
    present.touch(mode=0o755)
    machine = Machine("present")
    workspace = (
        CustomWorkspace(shell=machine)
        if isolated
        else LocalWorkspace(tmp_path, env={"PATH": str(tmp_path), "PATHEXT": ".EXE"})
    )
    async with agent(workspace).session() as session:
        await session.mount(Programs(Executable("present", install="install present")))
        await session.mount(Programs(Executable("present")))
        with pytest.raises(ExecutableError, match="install it here with: install absent"):
            await session.mount(Programs(Executable("absent", install="install absent")))
    assert machine.lines == []
    assert sorted(tmp_path.iterdir()) == [present]


async def test_a_plugin_with_executables_needs_a_workspace_with_a_shell():
    with pytest.raises(PluginDependencyError, match="Programs requires ExecutableInstaller"):
        async with agent(Programs(Executable("git"))).session():
            pytest.fail("The session must not open")


async def test_executables_must_be_declared_as_values(tmp_path):
    async with agent(sandbox(tmp_path, Machine())).session() as session:
        with pytest.raises(DeclarationError, match="must return Executable values"):
            await session.mount(Programs("yt-dlp"))


def test_executables_is_a_synchronous_provider():
    with pytest.raises(DeclarationError, match="synchronous content provider"):

        class Invalid(Plugin):
            async def executables(self):
                return []


@pytest.mark.parametrize("name", ["", "../tool", "-tool", "a b", "tool;ls", "tool\n"])
def test_names_are_plain_commands(name):
    with pytest.raises(ValidationError):
        Executable(name)


async def test_an_extension_brings_its_executables_and_a_failed_update_changes_nothing(tmp_path):
    source = tmp_path / "tube.py"
    source.write_text(TUBE, encoding="utf-8")
    machines = []

    def boot():
        machines.append(Machine())
        return machines[-1]

    load = call("load_extension", name="tube")
    model = ScriptedModel([load, "loaded", load, call("tube"), "kept", load, call("tube"), "new"])
    app = agent(
        Extensions(tmp_path),
        Sandbox(backend=boot, workspace=Workspace.copy_from(tmp_path)),
        model=model,
    )
    async with app.session() as session:
        await session.run("Load it")
        assert tool_results(model.requests[1])[-1].endswith("step on: tube. Installed: yt-dlp.")

        updated = TUBE.replace('"one"', '"two"')
        source.write_text(updated.replace("install yt-dlp==1", "fetch yt-dlp"), encoding="utf-8")
        await session.run("Update it")
        failure = tool_results(model.requests[3])[-1]
        assert failure.startswith("Extension 'tube' could not be prepared:")
        assert "no such package" in failure
        assert tool_results(model.requests[4])[-1] == "one"

        source.write_text(updated.replace("yt-dlp==1", "yt-dlp==2"), encoding="utf-8")
        await session.run("Update it again")
        assert tool_results(model.requests[-1])[-1] == "two"
        assert machines[0].lines == ["install yt-dlp==1", "fetch yt-dlp", "install yt-dlp==2"]
        state = session.state()

    async with app.session(state=state) as session:
        assert "tube" in session.tools
    assert machines[1].lines == ["install yt-dlp==2"]


async def test_returning_to_the_previous_extension_restores_its_executables(tmp_path):
    source = tmp_path / "tube.py"
    source.write_text(TUBE, encoding="utf-8")
    machine = Machine()
    load = call("load_extension", name="tube")
    model = ScriptedModel([load, "loaded", load, call("tube"), "kept"])
    async with agent(
        Extensions(tmp_path), sandbox(tmp_path, machine), model=model
    ).session() as session:
        await session.run("Load it")
        failing = (
            TUBE.replace("yt-dlp==1", "yt-dlp==2")
            + "\n    async def setup(self, scope):\n        raise RuntimeError\n"
        )
        source.write_text(failing, encoding="utf-8")
        await session.run("Update it")
        assert "is loaded again" in tool_results(model.requests[3])[-1]
        assert tool_results(model.requests[-1])[-1] == "one"
    assert machine.lines == ["install yt-dlp==1", "install yt-dlp==2", "install yt-dlp==1"]


async def test_an_extension_with_executables_reports_a_missing_shell(tmp_path):
    (tmp_path / "tube.py").write_text(TUBE, encoding="utf-8")
    model = ScriptedModel([call("load_extension", name="tube"), "done"])
    async with agent(Extensions(tmp_path), model=model).session() as session:
        await session.run("Load it")
        assert "require a workspace that runs commands" in tool_results(model.requests[-1])[-1]
        assert "tube" not in session.tools
