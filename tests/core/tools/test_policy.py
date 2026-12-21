import pytest

from harnessed import Agent, Context, Plugin, tool
from harnessed.models import ToolResult
from harnessed.plugins import ToolOutputPreview
from harnessed.testing import ScriptedModel, call

INSTRUCTIONS = "complete instructions " * 1000


def documentation(limit: int | None) -> Plugin:
    class Documentation(Plugin):
        @tool(name="content", readonly=True, output_limit=limit)
        async def documentation(self) -> str:
            return INSTRUCTIONS

    return Documentation()


async def read_instructions(*plugins: Plugin) -> ToolResult:
    model = ScriptedModel([call("content"), "done"])
    async with Agent(
        model=model, plugins=list(plugins), context=Context(max_tool_output_chars=256)
    ).session() as session:
        result = (await session.run("Read the instructions")).tool_calls[0][1]
    assert model.requests[1].messages[-1].text == result.text
    return result


async def test_unlimited_tool_output_skips_previews_and_the_context_limit():
    result = await read_instructions(documentation(None), ToolOutputPreview(threshold_tokens=1))
    assert result.content == INSTRUCTIONS and result.spill is None and result.truncation is None


async def test_tool_output_limit_replaces_the_context_limit():
    result = await read_instructions(documentation(512))
    assert len(result.content) == 512 and result.truncation.max_chars == 512


@pytest.mark.parametrize("limit", [True, 1, 255, 512.0, "none", "inherit"])
def test_output_policies_reject_untyped_or_too_small_limits(limit):
    with pytest.raises(ValueError):
        tool(output_limit=limit)(lambda: "instructions")
