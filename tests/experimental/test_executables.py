import os
import sys
from hashlib import sha256
from typing import override

import pytest

from harnessed import Agent, Plugin, ToolError
from harnessed.errors import PluginConflict
from harnessed.experimental import Extensions, Installable, Installables
from harnessed.filesystem import LocalFilesystem
from harnessed.integrations.sandbox import Sandbox, Workspace
from harnessed.shell import LocalShell
from harnessed.testing import ScriptedModel, call


class Artifacts(Plugin):
    def __init__(self, *items: Installable):
        super().__init__()
        self.items = items

    @override
    def installables(self) -> tuple[Installable, ...]:
        return self.items


class PythonBackend:
    def __init__(self):
        self.corrupt = False
        self.commands = []

    async def start(self, config):
        root = config.workspace.path
        self.filesystem = LocalFilesystem(root)
        self.shell = self
        self.directory = root / ".local" / "bin"
        env = {
            "HOME": str(root),
            "USERPROFILE": str(root),
            "PATH": str(self.directory),
        }
        if os.name == "nt":
            env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
        self.process = LocalShell(root=root, env=env)

    async def run(self, argv, *, cwd, timeout_seconds):
        assert argv[:3] == ["python3", "-I", "-c"]
        self.commands.append(argv)
        args = [sys.executable, *argv[1:]]
        if self.corrupt:
            args[-1] = "YmFk"
        return await self.process.run(args, cwd=cwd, timeout_seconds=timeout_seconds)

    async def aclose(self):
        pass


@pytest.fixture
def isolated(tmp_path):
    backend = PythonBackend()
    sandbox = Sandbox(backend=lambda: backend, workspace=Workspace.copy_from(tmp_path))
    return sandbox, backend


async def test_extension_snapshots_a_relative_executable_and_installs_it_on_demand(
    isolated, tmp_path
):
    sandbox, backend = isolated
    extension = tmp_path / "extension"
    source = extension / "bin" / "extract"
    source.parent.mkdir(parents=True)
    data = b"#!/usr/bin/env python3\n" + b"# a file larger than a command line\n" * 1500
    source.write_bytes(data)
    (extension / "media.py").write_text(
        """from harnessed import Plugin
from harnessed.experimental import Installable

class Media(Plugin):
    def installables(self):
        return [Installable.bundled('bin/extract')]
""",
        encoding="utf-8",
    )
    app = Agent(
        model=ScriptedModel([call("load_extension", name="media"), "done"]),
        plugins=[sandbox, Installables(allow=[Installable.bundled(source)]), Extensions(extension)],
    )
    async with app.session() as session:
        response = await session.run("Load the media extension")
        assert not response.tool_calls[0][1].is_error
        installer = session.scope[Installables]
        entries = await installer.list_installables()
        digest = sha256(data).hexdigest()
        assert len(entries) == 1 and entries[0].version == digest
        assert backend.commands == []
        source.write_bytes(b"edited later")
        await installer.ensure_installable("extract", digest, manager="bundled")
        target = backend.directory / "extract"
        assert target.read_bytes() == data
        assert len(backend.commands) > 1
        if os.name != "nt":
            assert os.access(target, os.X_OK)


async def test_corrupt_bytes_cannot_replace_an_installed_executable(isolated, tmp_path):
    sandbox, backend = isolated
    source = tmp_path / "cli"
    source.write_bytes(b"new")
    backend.corrupt = True
    app = Agent(model=ScriptedModel([]), plugins=[sandbox, Installables(on_mount=True)])
    async with app.session() as session:
        backend.directory.mkdir(parents=True)
        target = backend.directory / "cli"
        target.write_bytes(b"old")
        with pytest.raises(ToolError, match="SHA-256 mismatch"):
            await session.mount(Artifacts(Installable.bundled(source)))
        assert target.read_bytes() == b"old"
        assert list(backend.directory.iterdir()) == [target]
        assert await session.scope[Installables].list_installables() == ()


async def test_binary_checks_a_pinned_executable_before_downloading(isolated):
    sandbox, backend = isolated
    data = b"existing"
    digest = sha256(data).hexdigest()
    url = "https://example.invalid/path/cli"
    binary = Installable.binary(url=url, sha256=digest.upper())
    app = Agent(
        model=ScriptedModel([]), plugins=[sandbox, Installables(on_mount=True, allow=[binary])]
    )
    async with app.session() as session:
        backend.directory.mkdir(parents=True)
        target = backend.directory / "cli"
        target.write_bytes(data)
        with pytest.raises(ToolError, match="not allowed"):
            await session.mount(
                Artifacts(Installable.binary("https://other.invalid/cli", sha256=digest))
            )
        with pytest.raises(ToolError, match="not allowed"):
            await session.mount(Artifacts(Installable.binary(url, sha256="0" * 64)))
        assert backend.commands == []
        await session.mount(Artifacts(binary))
        assert target.read_bytes() == data
        assert backend.commands[0][-1] == url
        assert binary.name == "cli" and binary.version == digest


async def test_conflicting_file_destinations_are_rejected_before_commands(isolated, tmp_path):
    sandbox, backend = isolated
    source = tmp_path / "cli"
    source.write_bytes(b"bundled")
    binary = Installable.binary(url="https://example.invalid/cli", sha256="1" * 64)
    app = Agent(model=ScriptedModel([]), plugins=[sandbox, Installables(on_mount=True)])
    async with app.session() as session:
        with pytest.raises(PluginConflict):
            await session.mount(Artifacts(binary, Installable.bundled(source)))
        assert backend.commands == []


async def test_require_probes_path_without_invoking_the_program(isolated):
    sandbox, backend = isolated
    app = Agent(model=ScriptedModel([]), plugins=[sandbox, Installables(on_mount=True)])
    async with app.session() as session:
        with pytest.raises(ToolError, match="missing-tool on PATH"):
            await session.mount(Artifacts(Installable.require("missing-tool")))
        backend.directory.mkdir(parents=True)
        tool = backend.directory / ("cli.exe" if os.name == "nt" else "cli")
        tool.write_bytes(b"not an executable program")
        tool.chmod(0o755)
        await session.mount(Artifacts(Installable.require(tool.name)))
        assert len(backend.commands) == 2


@pytest.mark.parametrize("url", ["http://host/x", "file:///tmp/x", "https://user:pass@host/x"])
def test_binary_rejects_non_https_and_embedded_credentials(url):
    with pytest.raises(ValueError):
        Installable.binary(url, sha256="0" * 64)


def test_bundled_files_reject_traversal():
    with pytest.raises(ValueError):
        Installable.bundled("../private")


def test_required_commands_are_names_without_a_path():
    with pytest.raises(ValueError):
        Installable.require("/bin/git")


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"sha256": "bad"}, id="malformed-digest"),
        pytest.param({"name": "../tool", "sha256": "a" * 64}, id="name-with-traversal"),
    ],
)
def test_binary_rejects_malformed_digests_and_traversal(options):
    with pytest.raises(ValueError):
        Installable.binary("https://example.invalid/tool", **options)
