import re
from pathlib import Path

import pytest

from harnessed import Agent, Decision
from harnessed.plugins import ShellAction
from harnessed.testing import ScriptedModel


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
