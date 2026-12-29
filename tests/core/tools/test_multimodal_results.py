import pytest

from harnessed import Agent, Context, Plugin, Session, tool
from harnessed.context import ApproximateTokenCounter, ToolOutputLimit, count_content
from harnessed.models import (
    ImageDetail,
    ImagePart,
    ImageReference,
    ModelInfo,
    ModelRequest,
    Role,
    TextPart,
    ToolMessage,
    ToolResult,
)
from harnessed.plugins import Rules, when
from harnessed.plugins.output_preview import SpillStore, ToolOutputPreview
from harnessed.testing import ScriptedModel, call
from tests._audit import Audit, AuditProjection, roundtrip

IMAGE = ImagePart("data:image/png;base64,aW1hZ2U=", detail=ImageDetail.HIGH)
TEXT = "large tool output " * 500


async def assert_rule_note_kept(session: Session, tool_result: ToolResult) -> None:
    assert "Keep the image." in tool_result.text


async def assert_output_limited(session: Session, tool_result: ToolResult) -> None:
    assert tool_result.truncation and len(tool_result.text) <= 256
    assert ToolOutputLimit(256)(tool_result) is tool_result


async def assert_output_spilled(session: Session, tool_result: ToolResult) -> None:
    assert tool_result.spill
    full = await session.scope[SpillStore].read(tool_result.spill.path, limit=16000)
    assert TEXT in full and "Keep the image." in tool_result.text


@pytest.mark.parametrize(
    ("policy", "check_policy"),
    [
        ("plain", assert_rule_note_kept),
        ("limit", assert_output_limited),
        ("spill", assert_output_spilled),
    ],
)
async def test_multimodal_tool_loop_retains_images_and_metadata_through_replay(
    tmp_path, policy, check_policy
):
    class Screenshot(Plugin):
        @tool(readonly=True)
        def screenshot(self) -> ToolResult:
            return ToolResult((TextPart(TEXT), IMAGE), exit_code=0)

    plugins = [Screenshot(), Rules([when(tool=Screenshot.screenshot).note("Keep the image.")])]
    context = Context(max_tool_output_chars=256) if policy == "limit" else None
    if policy == "spill":
        plugins.append(ToolOutputPreview(threshold_tokens=32, preview_tokens=4))
    model = ScriptedModel(
        [call("screenshot"), "I can see it."],
        info=ModelInfo("vision", context_window=128_000, supports_images=True),
    )
    async with Agent(
        model=model,
        plugins=plugins,
        context=context,
    ).session() as session:
        session_audit = Audit(session)
        result = await session.run("Look at the screenshot.")
        tool_result = result.tool_calls[0][1]
        assert tool_result.exit_code == 0 and tool_result.rule_matches
        references = [p for p in tool_result.content if isinstance(p, ImageReference)]
        assert len(references) == 1 and references[0].detail == IMAGE.detail
        assert await session.assets.read(references[0].asset) == b"image"
        history = next(m for m in model.requests[1].messages if m.type == Role.TOOL)
        resolved = await session.log.resolve_request(
            ModelRequest((ToolMessage(tool_result.content, tool_call_id=history.tool_call_id),))
        )
        assert history.content == resolved.messages[0].content
        assert history.status == tool_result.status and history.exit_code == 0
        replay = AuditProjection([roundtrip(e) for e in session_audit.events])
        assert replay.messages == session.messages
        await check_policy(session, tool_result)
        counter = ApproximateTokenCounter()
        assert (
            count_content(counter, tool_result.content)
            == counter.count_text(tool_result.text) + 1024
        )
        without_images = ToolMessage(history.text, tool_call_id=history.tool_call_id)
        assert counter.count_request(ModelRequest((history,))) == (
            counter.count_request(ModelRequest((without_images,))) + 1024
        )


def test_notes_preserve_interleaved_text_and_images():
    result = ToolResult((TextPart("before"), IMAGE, TextPart("after")))
    noted = result.with_note("note")
    assert noted.content == (*result.content, TextPart("note"))
    assert noted.with_text("replacement").text == "replacement"
    assert IMAGE in noted.with_text("replacement").content
