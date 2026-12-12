import asyncio
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from harnessed import Agent, Approvals, Decision, Plugin, ToolError
from harnessed.errors import PluginConflict, PluginDependencyError
from harnessed.events import ApprovalRequestedEvent
from harnessed.experimental import Extensions, Installables, UvTool, installables
from harnessed.integrations.sandbox import Sandbox, Workspace
from harnessed.models import ShellExecution, ToolStatus
from harnessed.plugins import LocalWorkspace
from harnessed.plugins.filesystem import LocalFileSystem
from harnessed.plugins.shell import ProcResult, ShellBackend
from harnessed.testing import ScriptedModel, call

TUBE = """from harnessed import Plugin, Skill
from harnessed.experimental import UvTool, installables


class Tube(Plugin):
    @installables
    def programs(self):
        return [UvTool("yt-dlp")]

    def skills(self):
        return [Skill(name="tube", description="Find captions.", instructions="Use yt-dlp.")]
"""
DEADLINE_SECONDS = 5


class Programs(Plugin):
    def __init__(self, *items: UvTool) -> None:
        super().__init__()
        self.items = items

    @installables
    def programs(self) -> tuple[UvTool, ...]:
        return self.items


class RecordingBackend:
    def __init__(self):
        self.calls = []
        self.result = ProcResult(0, "", "")

    async def start(self, config):
        self.file_system = LocalFileSystem(config.workspace.path)
        self.shell = self

    def shell_execution(self, cwd):
        return ShellExecution(environment="test sandbox", working_directory="/workspace")

    async def run(self, argv, *, cwd, timeout_seconds):
        self.calls.append((argv, cwd, timeout_seconds))
        return self.result

    async def aclose(self):
        pass


def sandbox(root, backend):
    return Sandbox(backend=lambda: backend, workspace=Workspace.copy_from(root))


async def test_extension_skill_and_restore_only_declare_until_the_model_asks(tmp_path):
    source = tmp_path / "tube.py"
    source.write_text(TUBE, encoding="utf-8")
    model = ScriptedModel(
        [
            call("load_extension", name="tube"),
            call("load_skill", name="tube"),
            call("list_installables"),
            "ready",
            call("ensure_installable", name="yt-dlp"),
            "installed",
            call("load_extension", name="tube"),
            call("list_installables"),
            call("ensure_installable", name="yt-dlp"),
            call("unload_extension", name="tube"),
            call("list_installables"),
            "done",
        ]
    )
    isolated = Sandbox(backend=RecordingBackend, workspace=Workspace.copy_from(tmp_path))
    app = Agent(model=model, plugins=[isolated, Installables(), Extensions(tmp_path)])
    async with app.session() as session:
        backend = isolated.services(session).shell
        result = await session.run("Load Tube and read its skill")
        assert "Use yt-dlp." in result.tool_calls[1][1].text
        assert json.loads(result.tool_calls[2][1].text) == [{"name": "yt-dlp", "version": None}]
        assert backend.calls == []
        await session.run("Install it")
        assert len(backend.calls) == 1
        state = session.state()

    async with app.session(state=state) as session:
        fresh = isolated.services(session).shell
        assert fresh is not backend and fresh.calls == []
        assert await session.scope[Installables].list_installables() == (UvTool("yt-dlp"),)
        source.write_text(TUBE.replace("yt-dlp", "other"), encoding="utf-8")
        result = await session.run("Reload, try the old requirement, then unload")
        assert json.loads(result.tool_calls[1][1].text) == [{"name": "other", "version": None}]
        assert result.tool_calls[2][1].is_error
        assert json.loads(result.tool_calls[-1][1].text) == []
        assert fresh.calls == []


async def test_installation_requires_explicit_opt_in_and_a_sandbox(tmp_path):
    async with Agent(model=ScriptedModel([])).session() as session:
        assert "ensure_installable" not in session.tools
        assert "list_installables" not in session.tools
    agent = Agent(model=ScriptedModel([]), plugins=[Programs(UvTool("ruff"))])
    with pytest.raises(PluginDependencyError, match="requires Installables"):
        async with agent.session():
            pytest.fail("A contributor must have an installer")
    local = LocalWorkspace(root=tmp_path)
    agent = Agent(model=ScriptedModel([]), plugins=[local, Installables()])
    with pytest.raises(PluginDependencyError, match="requires sandbox shell"):
        async with agent.session():
            pytest.fail("The host shell must never receive install commands")


async def test_installations_follow_the_sandbox_even_with_a_separate_shell_binding(tmp_path):
    first = RecordingBackend()
    second = RecordingBackend()
    other = RecordingBackend()
    async with Agent(model=ScriptedModel([])).session() as session:
        await session.mount(Installables())
        await session.mount(Programs(UvTool("ruff")))
        async with session.mount(sandbox(tmp_path, first)):
            remove = session.scope.provide(ShellBackend, other)
            await session.scope.settle()
            assert session.scope[ShellBackend] is other
            await session.scope[Installables].ensure_installable("ruff")
            await remove()
        assert "ensure_installable" not in session.tools
        async with session.mount(sandbox(tmp_path, second)):
            installer = session.scope[Installables]
            assert await installer.list_installables() == (UvTool("ruff"),)
            assert second.calls == []
            await installer.ensure_installable("ruff")
        assert first.calls == second.calls and len(first.calls) == 1
        assert other.calls == []


async def test_missing_uv_reports_the_prerequisite_to_the_model(tmp_path):
    class NoUv(RecordingBackend):
        async def run(self, argv, *, cwd, timeout_seconds):
            raise FileNotFoundError("uv")

    model = ScriptedModel([call("ensure_installable", name="ruff"), "done"])
    app = Agent(
        model=model,
        plugins=[sandbox(tmp_path, NoUv()), Installables(), Programs(UvTool("ruff"))],
    )
    result = await app.run("Install ruff")
    assert result.tool_calls[0][1].is_error
    assert "sandbox must have uv on PATH" in result.tool_calls[0][1].text


async def test_approval_exposes_the_target_and_denial_runs_no_command(tmp_path):
    backend = RecordingBackend()
    model = ScriptedModel([call("ensure_installable", name="ruff", version="1.2"), "done"])
    policy = Approvals(ask=[Installables.ensure_installable], approver=lambda _: Decision.DENY)
    app = Agent(
        model=model,
        approvals=policy,
        plugins=[Programs(UvTool("ruff", "1.2")), Installables(), sandbox(tmp_path, backend)],
    )
    result = await app.run("Install ruff")
    assert result.tool_calls[0][1].status is ToolStatus.DENIED
    question = next(event for event in result.events if isinstance(event, ApprovalRequestedEvent))
    assert question.execution == backend.shell_execution(Path())
    assert backend.calls == []


async def test_only_exact_active_and_allowed_requirements_reach_uv(tmp_path):
    backend = RecordingBackend()
    pinned = UvTool("ruff", "1.2")
    app = Agent(
        model=ScriptedModel([]),
        plugins=[
            sandbox(tmp_path, backend),
            Installables(allow=[pinned, UvTool("missing")], timeout_seconds=17),
            Programs(pinned, UvTool("denied")),
        ],
    )
    async with app.session() as session:
        installer = session.scope[Installables]
        assert await installer.list_installables() == (pinned,)
        with pytest.raises(ToolError, match="not available"):
            await installer.ensure_installable("denied")
        with pytest.raises(ToolError, match="not available"):
            await installer.ensure_installable("missing")
        with pytest.raises(ToolError, match="not available"):
            await installer.ensure_installable("ruff")
        with pytest.raises(ToolError, match="not available"):
            await installer.ensure_installable("ruff", "2")
        assert backend.calls == []
        await installer.ensure_installable("ruff", "1.2")
        assert backend.calls == [
            (
                [
                    "uv",
                    "tool",
                    "install",
                    "--no-config",
                    "--no-python-downloads",
                    "--no-build",
                    "--",
                    "ruff==1.2",
                ],
                Path(),
                17,
            )
        ]


async def test_identical_requirements_share_the_catalog_and_conflicts_are_atomic(tmp_path):
    app = Agent(
        model=ScriptedModel([]), plugins=[sandbox(tmp_path, RecordingBackend()), Installables()]
    )
    async with app.session() as session:
        installer = session.scope[Installables]
        item = UvTool("ruff")
        async with session.mount(Programs(item)):
            first = await session.mount(Programs(item))
            assert await installer.list_installables() == (item,)
            await first.aclose()
            with pytest.raises(PluginConflict, match=r"ruff==1\.2"):
                await session.mount(Programs(UvTool("other"), UvTool("ruff", "1.2")))
            assert await installer.list_installables() == (item,)
        assert await installer.list_installables() == ()


async def test_waiting_ensure_checks_its_declaration_again_after_a_failed_install(tmp_path):
    started = asyncio.Event()
    release = asyncio.Event()

    class BusyBackend(RecordingBackend):
        async def run(self, argv, *, cwd, timeout_seconds):
            started.set()
            await asyncio.wait_for(release.wait(), DEADLINE_SECONDS)
            return await super().run(argv, cwd=cwd, timeout_seconds=timeout_seconds)

    backend = BusyBackend()
    backend.result = ProcResult(2, "", "index unavailable")
    app = Agent(model=ScriptedModel([]), plugins=[sandbox(tmp_path, backend), Installables()])
    async with app.session() as session, asyncio.timeout(DEADLINE_SECONDS):
        installer = session.scope[Installables]
        async with session.mount(Programs(UvTool("ruff"))):
            active = asyncio.create_task(installer.ensure_installable("ruff"))
            await asyncio.wait_for(started.wait(), DEADLINE_SECONDS)
            waiting = asyncio.create_task(installer.ensure_installable("ruff"))
            await asyncio.sleep(0)
            assert not waiting.done()
        async with session.mount(Programs(UvTool("ruff", "1.2"))):
            release.set()
            with pytest.raises(ToolError, match="index unavailable"):
                await active
            with pytest.raises(ToolError, match="not available"):
                await waiting
            backend.result = ProcResult(0, "", "")
            await installer.ensure_installable("ruff", "1.2")
        assert [args[-1] for args, _, _ in backend.calls] == ["ruff", "ruff==1.2"]


@pytest.mark.parametrize(
    ("name", "version"),
    [
        ("--force", None),
        ("../local", None),
        ("https://example.test/a.whl", None),
        ("a @ file:///a", None),
        ("a[b]", None),
        ("a", "1.*"),
        ("a", "1; echo"),
        ("a", "1\n"),
    ],
)
def test_uv_tool_rejects_non_registry_inputs(name, version):
    with pytest.raises(ValidationError):
        UvTool(name, version)
