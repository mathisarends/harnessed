import asyncio
import json
from dataclasses import asdict
from pathlib import Path
from typing import override

import pytest
from pydantic import ValidationError

from harnessed import Agent, ApprovalRules, Approvals, Decision, Plugin, ToolError
from harnessed.errors import PluginConflict, PluginDependencyError
from harnessed.events import ApprovalRequestedEvent
from harnessed.experimental import Extensions, Installable, Installables
from harnessed.filesystem import LocalFilesystem
from harnessed.integrations.sandbox import Sandbox, Workspace
from harnessed.models import ShellExecution, ToolStatus
from harnessed.plugins import LocalWorkspace
from harnessed.shell import ProcResult, ShellBackend
from harnessed.testing import ScriptedModel, call

TUBE = """from typing import override

from harnessed import Plugin, Skill, tool
from harnessed.experimental import Installable


class Tube(Plugin):
    @override
    def installables(self) -> list[Installable]:
        return [Installable.uv("yt-dlp")]

    @override
    def skills(self) -> list[Skill]:
        return [Skill(name="tube", description="Find captions.", instructions="Use yt-dlp.")]

    @tool
    async def tube_ready(self) -> str:
        return "ready"
"""
DEADLINE_SECONDS = 5


class Programs(Plugin):
    def __init__(self, *items: Installable) -> None:
        super().__init__()
        self.items = items

    @override
    def installables(self) -> tuple[Installable, ...]:
        return self.items


class RecordingBackend:
    def __init__(self, *responses: ProcResult):
        self.calls = []
        self.responses = iter(responses)
        self.result = ProcResult(0, "", "")

    async def start(self, config):
        self.filesystem = LocalFilesystem(config.workspace.path)
        self.shell = self

    def shell_execution(self, cwd):
        return ShellExecution(environment="test sandbox", working_directory="/workspace")

    async def run(self, argv, *, cwd, timeout_seconds):
        self.calls.append((argv, cwd, timeout_seconds))
        return next(self.responses, self.result)

    async def aclose(self):
        pass


async def catalog(installer):
    records = await installer.list_installables()
    return tuple(map(asdict, records))


def sandbox(root, backend):
    return Sandbox(backend=lambda: backend, workspace=Workspace.copy_from(root))


async def test_on_mount_prepares_before_setup_and_shares_active_requirements(tmp_path):
    backend = RecordingBackend()
    seen = []

    class Dependent(Programs):
        async def setup(self, scope):
            seen.append(len(backend.calls))

    package = Installable.uv("yt-dlp")
    app = Agent(
        model=ScriptedModel([]),
        plugins=[
            Dependent(package, package),
            Installables(on_mount=True),
            sandbox(tmp_path, backend),
        ],
    )
    async with app.session() as session:
        assert seen == [1]
        async with session.mount(Dependent(package)):
            assert seen == [1, 1]
        assert backend.calls[0][0][-1] == "yt-dlp"


async def test_extension_failure_does_not_publish_tools_skills_or_declarations(tmp_path):
    (tmp_path / "tube.py").write_text(TUBE, encoding="utf-8")
    load = call("load_extension", name="tube")
    model = ScriptedModel([load, call("load_skill", name="tube"), "failed", load, "ready"])
    backend = RecordingBackend(ProcResult(2, "", "missing wheel"))
    app = Agent(
        model=model,
        plugins=[
            sandbox(tmp_path, backend),
            Installables(on_mount=True),
            Extensions(tmp_path),
        ],
    )
    async with app.session() as session:
        failed = await session.run("Try loading Tube")
        assert failed.tool_calls[0][1].is_error
        assert "missing wheel" in failed.tool_calls[0][1].text
        assert failed.tool_calls[1][1].is_error
        assert "tube_ready" not in session.tools
        assert await session.scope[Installables].list_installables() == ()
        assert not session.state().plugin_values.get("harnessed.extensions")
        await session.run("Try again")
        assert "tube_ready" in session.tools
        assert len(backend.calls) == 2


async def test_on_mount_restores_extensions_into_a_fresh_sandbox_without_tool_calls(tmp_path):
    (tmp_path / "tube.py").write_text(TUBE, encoding="utf-8")
    isolated = Sandbox(backend=RecordingBackend, workspace=Workspace.copy_from(tmp_path))
    app = Agent(
        model=ScriptedModel([call("load_extension", name="tube"), "done"]),
        plugins=[isolated, Installables(on_mount=True), Extensions(tmp_path)],
    )
    async with app.session() as session:
        await session.run("Load Tube")
        initial = isolated.services(session).shell
        assert len(initial.calls) == 1
        state = session.state()
    async with app.session(state=state) as session:
        fresh = isolated.services(session).shell
        assert fresh is not initial and fresh.calls == initial.calls
        assert "tube_ready" in session.tools


async def test_on_mount_validates_all_requirements_before_running_any_command(tmp_path):
    backend = RecordingBackend()
    first = Installable.uv("ruff")
    installer = Installables(
        on_mount=True, allow=[first, Installable.uv("yt-dlp"), Installable.uv("yt-dlp", "1")]
    )
    app = Agent(model=ScriptedModel([]), plugins=[sandbox(tmp_path, backend), installer])
    async with app.session() as session:
        with pytest.raises(ToolError, match="not allowed"):
            await session.mount(Programs(first, Installable.npm("ruff")))
        with pytest.raises(PluginConflict, match="Conflicting"):
            await session.mount(
                Programs(first, Installable.uv("yt-dlp"), Installable.uv("yt-dlp", "1"))
            )
        assert backend.calls == []
        assert await session.scope[Installables].list_installables() == ()


async def test_npm_and_apt_install_missing_or_mismatched_packages_in_order(tmp_path):
    backend = RecordingBackend(
        ProcResult(0, '{"dependencies":{"@acme/cli":{"version":"1.0.0"}}}', ""),
        ProcResult(0, "", ""),
        ProcResult(1, "", "not installed"),
    )
    app = Agent(
        model=ScriptedModel([]),
        plugins=[
            sandbox(tmp_path, backend),
            Installables(on_mount=True),
            Programs(Installable.npm("@acme/cli", "1.2.3"), Installable.apt("ffmpeg", "7:6.1-1")),
        ],
    )
    async with app.session():
        assert [args for args, _, _ in backend.calls] == [
            ["npm", "ls", "--global", "--depth=0", "--json"],
            [
                "npm",
                "install",
                "--global",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
                "--",
                "@acme/cli@1.2.3",
            ],
            ["dpkg-query", "-W", "-f=${db:Status-Status} ${Version}", "--", "ffmpeg"],
            [
                "apt-get",
                "install",
                "--yes",
                "--no-install-recommends",
                "--no-remove",
                "--",
                "ffmpeg=7:6.1-1",
            ],
        ]


async def test_demand_call_selects_manager_and_reuses_installed_versions(tmp_path):
    backend = RecordingBackend(
        ProcResult(0, '{"dependencies":{"demo":{"version":"1.2.3"}}}', ""),
        ProcResult(0, "installed 5.2", ""),
    )
    model = ScriptedModel(
        [
            call("ensure_installable", name="demo", manager="npm", version="1.2.3"),
            call("ensure_installable", name="demo", manager="apt"),
            "done",
        ]
    )
    app = Agent(
        model=model,
        plugins=[
            sandbox(tmp_path, backend),
            Installables(),
            Programs(
                Installable.npm("demo", "1.2.3"), Installable.apt("demo"), Installable.uv("demo")
            ),
        ],
    )
    result = await app.run("Prepare the npm and apt packages")
    assert [value.status for _, value in result.tool_calls] == [ToolStatus.OK, ToolStatus.OK]
    assert [args[0] for args, _, _ in backend.calls] == ["npm", "dpkg-query"]


async def test_application_can_supply_its_own_manager_and_restrict_the_recipe(tmp_path):
    async def trusted(run: Installable.Run) -> None:
        await run(["trusted", "ensure", "analyze"])

    async def other(run: Installable.Run) -> None:
        pytest.fail("Only the application callback may run")

    backend = RecordingBackend()
    app = Agent(
        model=ScriptedModel([]),
        plugins=[
            sandbox(tmp_path, backend),
            Installables(allow=[Installable.custom("analyze", ensure=trusted)]),
            Programs(Installable.custom("analyze", ensure=other)),
        ],
    )
    async with app.session() as session:
        await session.scope[Installables].ensure_installable("analyze", manager="custom")
        assert [args for args, _, _ in backend.calls] == [["trusted", "ensure", "analyze"]]


def test_installables_is_a_synchronous_provider():
    with pytest.raises(TypeError, match="synchronous content provider"):

        class Invalid(Plugin):
            async def installables(self):
                return []


@pytest.mark.parametrize(
    ("recipe", "name", "version"),
    [
        (Installable.cargo, "--path", None),
        (Installable.cargo, "ripgrep", ">=12"),
        (Installable.pip, "file:///local", None),
        (Installable.pip, "pkg", "1.0.*"),
        (Installable.npm, "../tmp", None),
        (Installable.npm, "--force", None),
        (Installable.npm, "@org/tool", "latest"),
        (Installable.npm, "cli", "1.2"),
        (Installable.apt, "curl-", None),
        (Installable.apt, "ffmpeg", "1/unstable"),
        (Installable.apt, "foo.*", None),
    ],
)
def test_managers_reject_paths_flags_ranges_and_patterns(recipe, name, version):
    with pytest.raises(ValidationError):
        recipe(name, version)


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
        assert json.loads(result.tool_calls[2][1].text) == [
            {"manager": "uv", "name": "yt-dlp", "version": None}
        ]
        assert backend.calls == []
        await session.run("Install it")
        assert len(backend.calls) == 1
        state = session.state()

    async with app.session(state=state) as session:
        fresh = isolated.services(session).shell
        assert fresh is not backend and fresh.calls == []
        assert await catalog(session.scope[Installables]) == (
            {"manager": "uv", "name": "yt-dlp", "version": None},
        )
        source.write_text(TUBE.replace("yt-dlp", "other"), encoding="utf-8")
        result = await session.run("Reload, try the old requirement, then unload")
        assert json.loads(result.tool_calls[1][1].text) == [
            {"manager": "uv", "name": "other", "version": None}
        ]
        assert result.tool_calls[2][1].is_error
        assert json.loads(result.tool_calls[-1][1].text) == []
        assert fresh.calls == []


async def test_installation_requires_explicit_opt_in_and_a_sandbox(tmp_path):
    async with Agent(model=ScriptedModel([])).session() as session:
        assert "ensure_installable" not in session.tools
        assert "list_installables" not in session.tools
    agent = Agent(model=ScriptedModel([]), plugins=[Programs(Installable.uv("ruff"))])
    with pytest.raises(PluginDependencyError, match="requires InstallableRegistry"):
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
        await session.mount(Programs(Installable.uv("ruff")))
        async with session.mount(sandbox(tmp_path, first)):
            remove = session.scope.provide(ShellBackend, other)
            await session.scope.settle()
            assert session.scope[ShellBackend] is other
            await session.scope[Installables].ensure_installable("ruff")
            await remove()
        assert "ensure_installable" not in session.tools
        async with session.mount(sandbox(tmp_path, second)):
            installer = session.scope[Installables]
            assert await catalog(installer) == ({"manager": "uv", "name": "ruff", "version": None},)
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
        plugins=[sandbox(tmp_path, NoUv()), Installables(), Programs(Installable.uv("ruff"))],
    )
    result = await app.run("Install ruff")
    assert result.tool_calls[0][1].is_error
    assert "sandbox must have uv on PATH" in result.tool_calls[0][1].text


async def test_approval_exposes_the_target_and_denial_runs_no_command(tmp_path):
    backend = RecordingBackend()
    model = ScriptedModel([call("ensure_installable", name="ruff", version="1.2"), "done"])
    policy = Approvals(
        rules=ApprovalRules(ask=[Installables.ensure_installable]), approver=lambda _: Decision.DENY
    )
    app = Agent(
        model=model,
        approvals=policy,
        plugins=[
            Programs(Installable.uv("ruff", "1.2")),
            Installables(),
            sandbox(tmp_path, backend),
        ],
    )
    result = await app.run("Install ruff")
    assert result.tool_calls[0][1].status is ToolStatus.DENIED
    question = next(event for event in result.events if isinstance(event, ApprovalRequestedEvent))
    assert question.execution == backend.shell_execution(Path())
    assert backend.calls == []


async def test_only_exact_active_and_allowed_requirements_reach_uv(tmp_path):
    backend = RecordingBackend()
    pinned = Installable.uv("ruff", "1.2")
    app = Agent(
        model=ScriptedModel([]),
        plugins=[
            sandbox(tmp_path, backend),
            Installables(allow=[pinned, Installable.uv("missing")], timeout_seconds=17),
            Programs(pinned, Installable.uv("denied")),
        ],
    )
    async with app.session() as session:
        installer = session.scope[Installables]
        assert await catalog(installer) == ({"manager": "uv", "name": "ruff", "version": "1.2"},)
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
        item = Installable.uv("ruff")
        async with session.mount(Programs(item)):
            first = await session.mount(Programs(item))
            assert await catalog(installer) == ({"manager": "uv", "name": "ruff", "version": None},)
            await first.aclose()
            with pytest.raises(PluginConflict, match=r"ruff==1\.2"):
                await session.mount(
                    Programs(Installable.uv("other"), Installable.uv("ruff", "1.2"))
                )
            assert await catalog(installer) == ({"manager": "uv", "name": "ruff", "version": None},)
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
        async with session.mount(Programs(Installable.uv("ruff"))):
            active = asyncio.create_task(installer.ensure_installable("ruff"))
            await asyncio.wait_for(started.wait(), DEADLINE_SECONDS)
            waiting = asyncio.create_task(installer.ensure_installable("ruff"))
            await asyncio.sleep(0)
            assert not waiting.done()
        async with session.mount(Programs(Installable.uv("ruff", "1.2"))):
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
        Installable.uv(name, version)


async def test_factories_use_sandbox_managers_and_split_go_versions(tmp_path):
    backend = RecordingBackend()
    app = Agent(
        model=ScriptedModel([]),
        plugins=[
            sandbox(tmp_path, backend),
            Installables(on_mount=True),
            Programs(
                Installable.go("example.com/cli@v1.2.3"),
                Installable.go("example.com/linter"),
                Installable.cargo("ripgrep", "14.1.1"),
                Installable.cargo("bat"),
                Installable.pip("pandas", "2.2.3"),
            ),
        ],
    )
    async with app.session() as session:
        entries = await catalog(session.scope[Installables])
        assert entries[0] == {"manager": "go", "name": "example.com/cli", "version": "v1.2.3"}
        assert [args for args, _, _ in backend.calls] == [
            ["go", "install", "example.com/cli@v1.2.3"],
            ["go", "install", "example.com/linter@latest"],
            ["cargo", "install", "--version", "=14.1.1", "ripgrep"],
            ["cargo", "install", "bat"],
            [
                "python3",
                "-P",
                "-m",
                "pip",
                "install",
                "--no-input",
                "--disable-pip-version-check",
                "--only-binary=:all:",
                "--",
                "pandas==2.2.3",
            ],
        ]


@pytest.mark.parametrize(
    "spec",
    [
        "./cmd",
        "example.com/...",
        "example.com/x@main",
        "example.com/x@",
        "example.com/x@v1.2.3@v1.2.4",
    ],
)
def test_go_requires_a_single_package_and_optional_exact_release(spec):
    with pytest.raises(ValueError):
        Installable.go(spec)


async def test_custom_ensure_runs_only_when_requested_and_gets_a_sandbox_runner(tmp_path):
    async def ensure(run: Installable.Run) -> None:
        installed = await run(["vendor", "which", "tool"], absent_code=1)
        if not installed:
            await run(["vendor", "install", "tool"])

    backend = RecordingBackend(ProcResult(1, "", "missing"))
    app = Agent(
        model=ScriptedModel([]),
        plugins=[
            sandbox(tmp_path, backend),
            Installables(),
            Programs(Installable.custom("tool", ensure=ensure, version="v1")),
        ],
    )
    async with app.session() as session:
        installer = session.scope[Installables]
        assert await catalog(installer) == ({"manager": "custom", "name": "tool", "version": "v1"},)
        assert not backend.calls
        await installer.ensure_installable("tool", "v1", manager="custom")
        assert [args for args, _, _ in backend.calls] == [
            ["vendor", "which", "tool"],
            ["vendor", "install", "tool"],
        ]
