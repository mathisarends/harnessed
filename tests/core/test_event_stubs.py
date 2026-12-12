import ast
import subprocess
import sys
from pathlib import Path

import pytest
from setuptools import Distribution

from harnessed.stubs.build import BuildPy
from harnessed.stubs.compiler import render_stub

_TIMEOUT_SECONDS = 30
_PLUGIN = """\
from __future__ import annotations

from enum import StrEnum

import harnessed as sdk
from harnessed.events import TransientEvent
from . import events
from .events import CompletedEvent as Done

raise RuntimeError("The generator must never execute plugin code")


class Tag(StrEnum):
    PROGRESS = "training.progress"


@sdk.event(Tag.PROGRESS)
class ProgressEvent(TransientEvent):
    percent: float


TRAINING = (events.StartedEvent, ProgressEvent, Done, events.FailedEvent)


class Training(sdk.Plugin[sdk.PluginConfig]):
    emits = TRAINING

    async def train(self, rounds: int = 1) -> str:
        return "ran training"


class Advanced(Training):
    emits = (events.RestartedEvent,)
"""


def _generate(path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "harnessed.stubs", str(path), *args],
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_SECONDS,
        check=False,
    )


def test_stubs_preserve_signatures_and_use_original_event_names() -> None:
    result = render_stub(_PLUGIN, "training.py")
    assert result is not None
    compile(result, "training.pyi", "exec")
    assert "StartedEvent: _typing.TypeAlias = events.StartedEvent" in result
    assert "ProgressEvent: _typing.TypeAlias = _ProgressEvent" in result
    assert "CompletedEvent: _typing.TypeAlias = Done" in result
    assert "FailedEvent: _typing.TypeAlias = events.FailedEvent" in result
    assert "RestartedEvent: _typing.TypeAlias = events.RestartedEvent" in result
    assert "type: _typing.Literal[Tag.PROGRESS]" in result
    assert "async def train(self, rounds: int=1) -> str:" in result
    assert "ran training" not in result
    assert "RuntimeError" not in result


def test_builtin_members_follow_runtime_class_names_and_other_classes_are_ignored() -> None:
    unrelated = "class Job:\n    emits = make_events()\n"
    assert render_stub(unrelated, "job.py") is None
    module = """\
from harnessed import Plugin as Base
from harnessed.events import Model as Provider

class Retry(Base):
    emits = (Provider.RetryScheduledEvent,)
"""
    stub = render_stub(module, "plugin.py")
    assert stub is not None
    assert "ModelRetryScheduledEvent: _typing.TypeAlias = Provider.RetryScheduledEvent" in stub


@pytest.mark.parametrize(
    ("declaration", "message"),
    [
        ("other_events()", "tuple"),
        ("(create_event(),)", "named event classes"),
        ("(first.ProgressEvent, second.ProgressEvent)", "duplicate event name"),
    ],
)
def test_invalid_declarations_report_the_location(declaration: str, message: str) -> None:
    source = f"from harnessed import Plugin\nclass Example(Plugin):\n    emits = {declaration}"
    with pytest.raises(ValueError, match=rf"line 3: .*{message}"):
        render_stub(source, "example.py")


def test_cli_checks_read_only_updates_and_cleans_only_its_own_stubs(tmp_path: Path) -> None:
    source = tmp_path / "plugin.py"
    source.write_text(_PLUGIN, encoding="utf-8")
    target = source.with_suffix(".pyi")
    check = _generate(tmp_path, "--check")
    assert check.returncode == 1 and not target.exists()
    generated = _generate(tmp_path)
    assert generated.returncode == 0, generated.stderr
    original = target.read_bytes()
    assert _generate(tmp_path, "--check").returncode == 0
    source.write_text(_PLUGIN.replace("FailedEvent", "StoppedEvent"), encoding="utf-8")
    assert _generate(source, "--check").returncode == 1
    assert target.read_bytes() == original
    assert _generate(source).returncode == 0
    assert "StoppedEvent" in target.read_text(encoding="utf-8")
    source.unlink()
    assert _generate(tmp_path).returncode == 0
    assert not target.exists()


def test_generator_does_not_replace_hand_written_stubs(tmp_path: Path) -> None:
    source = tmp_path / "plugin.py"
    source.write_text(_PLUGIN, encoding="utf-8")
    target = source.with_suffix(".pyi")
    manual = "class Training: ...\n"
    target.write_text(manual, encoding="utf-8")
    result = _generate(tmp_path)
    assert result.returncode == 2 and "hand-written" in result.stderr
    assert target.read_text(encoding="utf-8") == manual


@pytest.mark.parametrize("editable", [False, True])
def test_setuptools_build_generates_types_in_the_install_location(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, editable: bool
) -> None:
    monkeypatch.chdir(tmp_path)
    package = tmp_path / "training"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "plugin.py").write_text(_PLUGIN, encoding="utf-8")
    distribution = Distribution({"packages": ["training"]})
    distribution.script_name = "setup.py"
    command = BuildPy(distribution)
    command.ensure_finalized()
    command.editable_mode = editable
    command.run()
    output = package if editable else Path(command.build_lib) / "training"
    stub = (output / "plugin.pyi").read_text(encoding="utf-8")
    assert "class Training" in stub
    assert ast.parse(stub)
    assert (package / "plugin.pyi").exists() is editable
    if not editable:
        assert (output / "py.typed").exists()
