import ast
import re
import tomllib
from collections.abc import Iterator
from pathlib import Path

from harnessed import hooks

ROOT = Path(__file__).resolve().parents[1]
IMPORT_HOMES = {
    "harnessed": {
        "Plugin",
        "PluginScope",
        "PluginState",
        "Service",
        "Instructions",
        "SystemPrompt",
        "Skill",
        "SkillSource",
        "ToolError",
        "hook",
        "needs",
        "observes",
        "Inject",
        "tool",
    },
    "harnessed.backends": {"Filesystem", "Shell", "LocalFilesystem", "LocalShell", "ProcessResult"},
    "harnessed.plugins": {
        "BubblewrapSandbox",
        "CustomWorkspace",
        "DockerSandbox",
        "DockerSandboxInstance",
        "FileTools",
        "LocalWorkspace",
        "Sandbox",
        "ShellTools",
    },
    "harnessed.sandbox": {"NetworkAccess", "SandboxLimits", "Workspace", "WorkspaceSnapshot"},
    "harnessed.hooks": set(hooks.__all__),
    "harnessed.kernel": {"Scope", "Key", "Waterfall", "Bail", "Emit"},
}
PYTHON_BLOCK = re.compile(r"^```(?:python|py)[ \t]*\n(.*?)^```", re.MULTILINE | re.DOTALL)


def test_smelt_skill_matches_the_cli_pin() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = (ROOT / ".agents/skills/smelt/VERSION").read_text(encoding="utf-8").strip()
    assert f"smelt-cli=={version}" in config["dependency-groups"]["dev"]


def _consumer_sources() -> Iterator[tuple[Path, ast.Module]]:
    for path in (ROOT / "examples").rglob("*.py"):
        yield path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for path in (ROOT / "README.md", *(ROOT / "docs").rglob("*.md")):
        text = path.read_text(encoding="utf-8")
        for block in PYTHON_BLOCK.finditer(text):
            if "import" in block[1] and "harnessed" in block[1]:
                offset = text.count("\n", 0, block.start(1))
                yield path, ast.parse("\n" * offset + block[1], filename=str(path))


def _sdk_imports(tree: ast.Module) -> Iterator[tuple[str, ast.alias]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.partition(".")[0] == "harnessed":
                for alias in node.names:
                    yield node.module, alias
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("harnessed."):
                    yield "", alias


def test_consumer_imports_use_public_entry_points() -> None:
    homes = {name: module for module, names in IMPORT_HOMES.items() for name in names}
    checked = set()
    errors = []
    for path, tree in _consumer_sources():
        for module, alias in _sdk_imports(tree):
            checked.add(path.suffix)
            target = f"{module}.{alias.name}" if module else alias.name
            location = f"{path.relative_to(ROOT)}:{alias.lineno}"
            if target == "harnessed.runtime" or target.startswith("harnessed.runtime."):
                errors.append(f"{location}: {target} is internal")
            elif alias.name in homes and module != homes[alias.name]:
                errors.append(f"{location}: use from {homes[alias.name]} import {alias.name}")
    assert checked == {".py", ".md"}
    assert not errors, "\n".join(errors)


def test_public_sdk_errors_share_a_base_and_preserve_builtin_handlers() -> None:
    from harnessed import ToolError
    from harnessed.context import SummaryError
    from harnessed.errors import (
        CommandTimeout,
        HarnessedError,
        NetworkUnavailable,
        SandboxError,
        SandboxTimeout,
    )

    assert issubclass(ToolError, HarnessedError)
    assert issubclass(SummaryError, HarnessedError) and issubclass(SummaryError, ValueError)
    assert issubclass(CommandTimeout, HarnessedError) and issubclass(CommandTimeout, TimeoutError)
    assert issubclass(SandboxTimeout, CommandTimeout) and issubclass(SandboxTimeout, SandboxError)
    assert issubclass(NetworkUnavailable, HarnessedError)
