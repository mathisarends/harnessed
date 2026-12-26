import json
from pathlib import Path

import pytest

from harnessed import Plugin
from harnessed.filesystem import Filesystem
from harnessed.kernel import PluginScope, PluginStatus, Scope, as_plugin_spec
from harnessed.models import ToolCall
from harnessed.plugins import FileTools, ShellTools
from harnessed.runtime.services import RuntimeServices
from harnessed.shell import ProcessResult, Shell
from harnessed.tools import ToolRegistry


class MemoryFS:
    def __init__(self, label):
        self.label = label

    async def read(self, path: Path, *, offset: int = 0, limit: int | None = None) -> str:
        return self.label[offset : None if limit is None else offset + limit]

    async def write(self, path: Path, text: str) -> None:
        pass


class MemoryShell:
    def __init__(self, label):
        self.label = label

    async def run(
        self, argv: list[str], *, cwd: Path = Path(), timeout_seconds: float = 30.0
    ) -> ProcessResult:
        return ProcessResult(0, self.label, "")


FEATURES = [
    (
        FileTools,
        Filesystem,
        MemoryFS,
        {"read_file", "write_file", "list_dir", "glob", "grep", "edit", "delete_file"},
    ),
    (ShellTools, Shell, MemoryShell, {"run_command"}),
]


async def invoke(registry, key):
    if key is Filesystem:
        return (await registry.execute(ToolCall("read_file", {"path": "example.txt"}))).content
    result = await registry.execute(ToolCall("run_command", {"argv": ["example"]}))
    assert not result.is_error
    return json.loads(result.content)["stdout"]


@pytest.mark.parametrize("feature, key, backend, names", FEATURES)
async def test_builtin_features_declare_lifetime_needs_and_wait_for_the_backend(
    feature,
    key,
    backend,
    names,
):
    spec = feature()
    assert as_plugin_spec(spec).needs == (key, ToolRegistry)

    class Provider(Plugin):
        def __init__(self, label: str) -> None:
            super().__init__()
            self.label = label

        async def setup(self, scope: PluginScope) -> None:
            scope.provide(key, backend(self.label))

    async with Scope() as scope:
        await scope.plugin(RuntimeServices())
        registry = scope[ToolRegistry]
        handle = await scope.plugin(spec)
        assert handle.status == PluginStatus.WAITING and registry.definitions == ()
        first = await scope.plugin(Provider("first"))
        await scope.settle()
        original = handle.scope
        assert handle.status == PluginStatus.ACTIVE
        assert {definition.name for definition in registry.definitions} == names
        assert await invoke(registry, key) == "first"

        override = scope.provide(key, backend("override"))
        await scope.settle()
        assert original._closed and handle.scope is not original
        assert await invoke(registry, key) == "override"
        await override()
        await scope.settle()
        assert await invoke(registry, key) == "first"

        await first.aclose()
        assert handle.status == PluginStatus.WAITING and registry.definitions == ()
        await scope.plugin(Provider("second"))
        await scope.settle()
        assert handle.status == PluginStatus.ACTIVE
        assert await invoke(registry, key) == "second"
        assert len(registry.definitions) == len(names)


@pytest.mark.parametrize("feature, key, backend, names", FEATURES)
async def test_registry_replacement_rebuilds_builtin_registrations_without_duplicates(
    feature,
    key,
    backend,
    names,
):
    async with Scope() as scope:
        scope.provide(key, backend("ready"))
        handle = await scope.plugin(feature())
        assert handle.status == PluginStatus.WAITING
        first, second = ToolRegistry(scope), ToolRegistry(scope)
        scope.provide(ToolRegistry, first)
        await scope.settle()
        original = handle.scope
        assert {definition.name for definition in first.definitions} == names
        remove_override = scope.provide(ToolRegistry, second)
        await scope.settle()
        assert handle.scope is not original and original._closed
        assert first.definitions == ()
        assert {definition.name for definition in second.definitions} == names
        await remove_override()
        await scope.settle()
        assert second.definitions == ()
        assert {definition.name for definition in first.definitions} == names
        assert await invoke(first, key) == "ready"
