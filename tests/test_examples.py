import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from harnessed import Agent, Decision
from harnessed.plugins import ShellAction
from harnessed.testing import ScriptedModel

_RUN_EXAMPLE = """
import faulthandler
import runpy
import sys

module = sys.argv.pop(1)
faulthandler.dump_traceback_later(15, repeat=True)
runpy.run_module(module, run_name="__main__", alter_sys=True)
"""


_STAGES = ("getting_started", "applications", "plugin_authoring")
_EXTERNAL_EXAMPLES = frozenset(
    {
        "examples.getting_started.deepseek",
        "examples.applications.mcp",
    }
)
_VOICE_EXAMPLES = (
    "examples.applications.voice_agent",
    "examples.applications.live_controls",
    "examples.applications.live_audio",
    "examples.applications.live_camera",
)
_OFFLINE_EXAMPLES = (
    "examples.getting_started.tool_agent",
    "examples.getting_started.plugins",
    "examples.getting_started.basic_stream",
    "examples.getting_started.structured_output",
    "examples.applications.approvals",
    "examples.applications.ui_stream",
    "examples.applications.inbox",
    "examples.applications.session_control",
    "examples.applications.parallel_tools",
    "examples.applications.background_shell",
    "examples.applications.sandbox",
    "examples.applications.skills",
    "examples.applications.output_limits",
    "examples.applications.output_preview",
    "examples.applications.compaction_policies",
    "examples.applications.context_strategies",
    "examples.applications.session_state",
    "examples.applications.external_state",
    "examples.applications.session_commits",
    "examples.applications.typed_documents",
    "examples.applications.atomic_commits",
    "examples.applications.subagents",
    "examples.applications.background_subagents",
    "examples.applications.tracing",
    "examples.applications.review_approvals",
    "examples.applications.crash_recovery",
    "examples.applications.extensions",
    *_VOICE_EXAMPLES,
    "examples.applications.agent_tool",
    "examples.applications.plan_execute",
    "examples.plugin_authoring.explicit_composition",
    "examples.plugin_authoring.tool_context",
    "examples.plugin_authoring.validated_forms",
    "examples.plugin_authoring.conditional_tools",
    "examples.plugin_authoring.conditional_parameters",
    "examples.plugin_authoring.system_prompts",
    "examples.plugin_authoring.class_plugins",
    "examples.plugin_authoring.failure_nudge",
    "examples.plugin_authoring.rules",
    "examples.plugin_authoring.context",
    "examples.plugin_authoring.observations",
    "examples.plugin_authoring.custom_events",
    "examples.plugin_authoring.plugin_recipes",
    "examples.plugin_authoring.plugin_lifecycle",
    "examples.plugin_authoring.tool_lifetimes",
    "examples.plugin_authoring.temporal_needs",
    "examples.plugin_authoring.layered_sdk",
    "examples.plugin_authoring.models",
)


@pytest.mark.parametrize("module", _OFFLINE_EXAMPLES)
def test_offline_sdk_example_runs(module):
    if module == "examples.applications.tracing":
        pytest.importorskip("opentelemetry.sdk")
    if module in _VOICE_EXAMPLES:
        pytest.importorskip("openai")
        pytest.importorskip("websockets")
    if module == "examples.applications.live_camera":
        pytest.importorskip("PIL")
    try:
        result = subprocess.run(
            [sys.executable, "-c", _RUN_EXAMPLE, module],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=45,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
    except subprocess.TimeoutExpired as error:
        output = error.stderr or b""
        details = output.decode("utf-8", errors="replace") if isinstance(output, bytes) else output
        pytest.fail(f"{module} timed out; child traceback:\n{details[-8000:]}", pytrace=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout


def test_guide_lists_every_example_in_a_contiguous_learning_path():
    root = Path(__file__).resolve().parents[1]
    guide = (root / "docs/guides/examples.md").read_text(encoding="utf-8")
    listed = {
        f"examples.{stage}.{name}"
        for stage, name in re.findall(r"\bexamples[./](\w+)[./](\w+)", guide)
    }
    found = set()
    numbers = []
    for stage in _STAGES:
        runnable = [
            path.stem
            for path in (root / "examples" / stage).glob("*.py")
            if '__name__ == "__main__"' in path.read_text(encoding="utf-8")
        ]
        numbers.extend(f"{number:02}" for number in range(1, len(runnable) + 1))
        found.update(f"examples.{stage}.{name}" for name in runnable)
    assert found == set(_OFFLINE_EXAMPLES) | _EXTERNAL_EXAMPLES
    assert listed == found
    assert re.findall(r"^\| (\d\d) \|", guide, re.MULTILINE) == numbers


@pytest.fixture
def readme_coder() -> Agent:

    readme = Path(__file__).resolve().parents[1] / "README.md"
    blocks = re.findall(r"```python\n(.*?)```", readme.read_text(encoding="utf-8"), re.DOTALL)
    (source,) = [block for block in blocks if "coder = Agent(" in block]
    offline = source.replace('model="deepseek:deepseek-chat"', "model=offline_model")
    assert offline != source
    namespace: dict[str, object] = {"offline_model": ScriptedModel([])}
    exec(compile(offline, str(readme), "exec"), namespace)
    coder = namespace["coder"]
    assert isinstance(coder, Agent)
    return coder


async def test_readme_coding_agent_mounts_with_shell_approval(readme_coder: Agent):
    assert (ShellAction.EXECUTE, Decision.ASK) in readme_coder.approvals.selectors
    async with readme_coder.session() as session:
        assert "run_command" in session.tools
