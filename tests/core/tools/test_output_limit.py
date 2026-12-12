import json
import sys

import pytest

from harnessed import Agent as Application
from harnessed import Approvals, Context, Decision, Plugin, hook, tool
from harnessed.context.tool_output_limit import ToolOutputLimit
from harnessed.events import ToolCallFinishedEvent, ToolExecutionFinishedEvent
from harnessed.events.codec import builtin_codec
from harnessed.models import ModelChunk, ToolCall, ToolResult, ToolStatus
from harnessed.plugins import FilesystemTools, LocalWorkspace, ShellTools, ToolOutputPreview
from harnessed.sessions.files import SessionFiles
from harnessed.testing import ScriptedModel
from harnessed.tools import ToolError, ToolRegistry
from harnessed.tools.hooks import ReviewToolResult
from tests._audit import Audit, AuditProjection


def test_output_limit_includes_notice_keeps_head_and_tail_and_is_idempotent():
    limit = ToolOutputLimit(max_chars=512)
    unchanged = ToolResult("x" * 512, exit_code=0)
    assert limit.apply(unchanged) is unchanged
    source = ToolResult("HEAD\n" + "x" * 2000 + "\nTAIL ERROR", ToolStatus.ERROR, exit_code=3)
    result = limit.apply(source)
    assert len(result.content) == 512
    assert result.content.startswith("HEAD\n") and result.content.endswith("\nTAIL ERROR")
    assert "Output truncated" in result.content and "offset/limit" in result.content
    assert result.status == ToolStatus.ERROR and result.exit_code == 3 and result.is_error
    assert result.truncation.original_chars == len(source.content)
    assert result.truncation.retained_chars < 512
    assert result.truncation.max_chars == 512
    assert result.with_note("reviewed").truncation == result.truncation
    assert limit.apply(result) is result


@pytest.mark.parametrize("max_chars", [0, 255, True, 512.5])
def test_invalid_output_limits_are_rejected(max_chars):
    with pytest.raises(ValueError, match="max_chars"):
        ToolOutputLimit(max_chars)


async def test_two_megabyte_result_is_bounded_in_model_log_and_replay_by_default(tmp_path):
    source = "HEAD\n" + "x" * (2 * 1024 * 1024) + "\nTAIL ERROR"

    class FeaturesPlugin(Plugin):
        @tool
        async def cat(self) -> ToolResult:
            return ToolResult(source, ToolStatus.ERROR, exit_code=3)

    features = FeaturesPlugin(name="large")

    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("cat"))], "done"])
    async with Application(
        model=model, approvals=Approvals(default=Decision.ALLOW), plugins=[features]
    ).session() as agent:
        agent_audit = Audit(agent)
        await agent.run("inspect")
        result = next(e.result for e in agent_audit.events if isinstance(e, ToolCallFinishedEvent))
        assert len(result.content) == 32000
        assert result.content.startswith("HEAD") and result.content.endswith("TAIL ERROR")
        assert model.requests[1].messages[-1].text == result.content
        assert result.truncation.original_chars == len(source)
        receipt = agent.last(ToolExecutionFinishedEvent).result
        assert len(receipt.content) == 32000
        assert receipt.truncation.original_chars == len(source)
        restored = tuple(
            builtin_codec().decode(builtin_codec().encode(e)) for e in agent_audit.events
        )
        assert AuditProjection(restored).messages == agent.log.messages
        replayed = next(e.result for e in restored if isinstance(e, ToolCallFinishedEvent))
        assert replayed == result and replayed.exit_code == 3
    # The unreviewed receipt adds one bounded copy to the durable audit trail.
    assert (
        len(json.dumps([builtin_codec().encode(e) for e in restored]))
        < 5 * ToolOutputLimit().max_chars
    )


@pytest.mark.parametrize("stage", ["execution", "review", "error"])
async def test_final_guard_also_limits_review_enrichment_and_tool_errors(stage):
    text = "ä😀" * 100000

    class FeaturesPlugin(Plugin):
        @tool
        async def large(self) -> str:
            if stage == "error":
                raise ToolError(text)
            return text if stage == "execution" else "small"

        @hook(ReviewToolResult)
        async def review(self, event, next_):
            result = await next_()
            return result.with_note(text) if stage == "review" else result

    features = FeaturesPlugin(name="enrichment")

    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("large"))], "done"])
    async with Application(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[features],
        context=Context(max_tool_output_chars=512),
    ).session() as agent:
        agent_audit = Audit(agent)
        await agent.run("go")
        result = next(e.result for e in agent_audit.events if isinstance(e, ToolCallFinishedEvent))
        assert len(result.content) <= 512 and result.truncation is not None
        assert (result.status == ToolStatus.ERROR) == (stage == "error")
        assert builtin_codec().decode(
            json.loads(
                json.dumps(
                    builtin_codec().encode(
                        ToolCallFinishedEvent(ToolCall("call", id="call"), result)
                    )
                )
            )
        ) == ToolCallFinishedEvent(ToolCall("call", id="call"), result)
        assert model.requests[-1].messages[-1].text == result.content


async def test_output_budget_is_configured_on_the_loop():

    class FeaturesPlugin(Plugin):
        @tool
        async def large(self) -> str:
            return "x" * 10000

    features = FeaturesPlugin(name="budget")

    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("large"))], "done"])
    harness = Application(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[features],
        context=Context(max_tool_output_chars=512),
    )
    async with harness.session() as agent:
        agent_audit = Audit(agent)
        await agent.run("go")
        result = next(e.result for e in agent_audit.events if isinstance(e, ToolCallFinishedEvent))
        assert len(result.content) == 512


async def test_spill_retains_full_output_before_the_final_limit_is_applied(tmp_path):
    original = "full output\n" * 200000

    class FeaturesPlugin(Plugin):
        @tool
        async def large(self) -> str:
            return original

    features = FeaturesPlugin(name="spill")

    model = ScriptedModel([[ModelChunk(tool_call=ToolCall("large"))], "done"])
    spill = ToolOutputPreview(threshold_tokens=100)
    async with Application(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[features, spill],
        context=Context(max_tool_output_chars=4096),
    ).session() as agent:
        agent_audit = Audit(agent)
        await agent.run("go")
        result = next(e.result for e in agent_audit.events if isinstance(e, ToolCallFinishedEvent))
        assert result.spill is not None and len(result.content) <= 4096
        files = agent.scope[SessionFiles]
        chunks = [
            await files.read(result.spill.path, offset=offset, limit=16000)
            for offset in range(0, len(original), 16000)
        ]
        assert "".join(chunks) == original
        assert "read_tool_output" in result.content


async def test_read_file_supports_bounded_unicode_character_ranges_and_continuation(tmp_path):
    original = "ä😀abc" * 3000
    (tmp_path / "large.txt").write_text(original, encoding="utf-8")
    async with Application(
        model=ScriptedModel([]),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[LocalWorkspace(root=tmp_path), FilesystemTools()],
    ).session() as agent:
        registry = agent.scope[ToolRegistry]
        result = await registry.execute(ToolCall("read_file", {"path": "large.txt"}))
        assert result.content.startswith(original[:8000])
        assert "offset=8000, limit=8000" in result.content
        page = await registry.execute(
            ToolCall("read_file", {"path": "large.txt", "offset": 1, "limit": 2})
        )
        assert page.content.startswith("😀a") and "offset=3, limit=2" in page.content
        tail = await registry.execute(
            ToolCall("read_file", {"path": "large.txt", "offset": len(original) - 5, "limit": 5})
        )
        assert tail.content == original[-5:]
        for arguments in ({"offset": -1}, {"limit": 0}, {"limit": 16001}):
            invalid = await registry.execute(
                ToolCall("read_file", {"path": "large.txt", **arguments})
            )
            assert invalid.is_error


async def test_large_shell_stdout_stderr_and_exit_code_remain_bounded(tmp_path):
    model = ScriptedModel(
        [
            [
                ModelChunk(
                    tool_call=ToolCall(
                        "run_command",
                        {
                            "argv": [
                                sys.executable,
                                "-c",
                                "import sys; print('x' * (2 * 1024 * 1024)); "
                                "print('TAIL_ERROR', file=sys.stderr); sys.exit(3)",
                            ]
                        },
                    )
                )
            ],
            "done",
        ]
    )
    async with Application(
        model=model,
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[LocalWorkspace(root=tmp_path), ShellTools()],
        context=Context(max_tool_output_chars=1024),
    ).session() as agent:
        agent_audit = Audit(agent)
        await agent.run("go")
        result = next(e.result for e in agent_audit.events if isinstance(e, ToolCallFinishedEvent))
        assert len(result.content) == 1024 and "TAIL_ERROR" in result.content
        assert result.status == ToolStatus.ERROR and result.exit_code == 3
        assert 500000 < result.truncation.original_chars < 1048576
        assert "stdout truncated" in result.content


async def test_a_mounted_context_limits_tool_output_until_it_is_removed():
    class FeaturesPlugin(Plugin):
        @tool
        async def large(self) -> str:
            return "x" * 10000

    model = ScriptedModel(
        [
            [ModelChunk(tool_call=ToolCall("large"))],
            "one",
            [ModelChunk(tool_call=ToolCall("large"))],
            "two",
        ]
    )
    async with Application(model=model, plugins=[FeaturesPlugin()]).session() as agent:
        async with agent.mount(Context(max_tool_output_chars=512)):
            limited = await agent.run("go")
        restored = await agent.run("go")
    assert len(limited.tool_calls[0][1].content) <= 512
    assert len(restored.tool_calls[0][1].content) == 10000
