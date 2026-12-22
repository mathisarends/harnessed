import json
import os
import subprocess
import sys

import pytest

from harnessed.integrations.sandbox.transport import worker_source


@pytest.mark.parametrize(
    ("arguments", "operations", "greeting"),
    [
        ([], ["invalid-operation"], []),
        (["--serve"], ["invalid-operation", "another-invalid-operation"], [{"ready": True}]),
    ],
    ids=["single", "serve"],
)
def test_bundled_worker_runs_without_site_packages_or_workspace_imports(
    tmp_path, arguments, operations, greeting
):
    for name in ("harnessed", "_harnessed_worker"):
        package = tmp_path / name
        package.mkdir()
        (package / "__init__.py").write_text("raise AssertionError('workspace import')\n")
    (tmp_path / "json.py").write_text("raise AssertionError('workspace stdlib shadow')\n")
    command = [sys.executable, "-I", "-S", "-c", worker_source(), *arguments]
    payload = "\n".join(json.dumps({"operation": name}) for name in operations) + "\n"
    result = subprocess.run(
        command,
        input=payload,
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    assert replies[: len(greeting)] == greeting
    answers = replies[len(greeting) :]
    assert len(answers) == len(operations)
    for reply, operation in zip(answers, operations, strict=True):
        assert reply["value"] is None
        assert reply["error_type"] == "ValueError"
        assert operation in reply["error"]
