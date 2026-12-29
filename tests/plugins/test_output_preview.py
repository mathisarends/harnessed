import pytest
from pydantic import ValidationError

from harnessed import Agent, Context, Plugin, ToolError, tool
from harnessed.events import SpillCreatedEvent, SpillExpiredEvent
from harnessed.models import ImagePart, TextPart, ToolCall, ToolResult, ToolStatus
from harnessed.plugins import Rules, ToolOutputPreview, when
from harnessed.plugins.output_preview import SpillStore
from harnessed.sessions.files import SessionFiles
from harnessed.testing import ScriptedModel, call
from tests._audit import Audit, roundtrip


class Source(Plugin):
    @tool(readonly=True)
    async def source(self, text: str) -> ToolResult:
        return ToolResult(
            (TextPart(text), ImagePart("https://example.test/image.png")),
            ToolStatus.ERROR,
            exit_code=3,
        )


def configure(model, *, plugins=(), context=None):
    return Agent(
        model=model,
        plugins=[Source(), *plugins],
        context=context,
    )


async def test_spill_is_owned_by_its_session_and_resumes_with_exact_content(tmp_path):
    text = "ä😀line\r\n" * 1000
    app = configure(
        ScriptedModel([call("source", text=text), "stored"]),
        plugins=[
            ToolOutputPreview(threshold_tokens=32, preview_tokens=8),
            Rules([when(tool=Source.source, result_tokens_over=100).note("Important note.")]),
        ],
    )
    async with app.session() as session:
        session_audit = Audit(session)
        result = (await session.run("read")).tool_calls[0][1]
        assert result.spill and result.exit_code == 3 and result.status == ToolStatus.ERROR
        assert "Important note." in result.text and result.rule_matches
        assert sum(isinstance(p, ImagePart) for p in result.content) == 1
        ref = result.spill
        assert ref.path.startswith("spills/") and str(tmp_path) not in result.text
        assert await session.scope[SpillStore].read(ref.path, offset=1, limit=2) == "😀l"
        events = session_audit.events
        assert tuple(roundtrip(e) for e in events) == events
        state = session.state()
    app = configure(ScriptedModel([]), plugins=[ToolOutputPreview(threshold_tokens=32)])
    async with app.session(state=state) as session:
        assert await session.scope[SpillStore].read(ref.path, limit=16000) == text
    async with app.session() as session:
        with pytest.raises(ToolError, match="this session"):
            await session.scope[SpillStore].read(ref.path)


async def test_retention_expiration_is_durable_and_cannot_be_reactivated_by_old_results():
    model = ScriptedModel(
        [call("source", text="a" * 1000), "one", call("source", text="b" * 1000), "two"]
    )
    app = configure(
        model, plugins=[ToolOutputPreview(threshold_tokens=8, max_files=1, max_bytes=1200)]
    )
    async with app.session() as session:
        first = (await session.run("one")).tool_calls[0][1].spill
        second = (await session.run("two")).tool_calls[0][1].spill
        assert first and second
        assert [entry.key for entry in await session.scope[SessionFiles].entries()] == [second.path]
        assert session.last(SpillExpiredEvent).ref == first
        assert await session.scope[SpillStore].read(second.path, limit=2) == "bb"
        with pytest.raises(ToolError, match="expired"):
            await session.scope[SpillStore].read(first.path)
        state = session.state()
    async with app.session(state=state) as session:
        with pytest.raises(ToolError, match="does not belong"):
            await session.scope[SpillStore].read(first.path)
        assert await session.scope[SpillStore].read(second.path, limit=2) == "bb"


async def test_spill_budget_falls_back_to_the_final_output_limit_without_losing_metadata():
    app = configure(
        ScriptedModel([call("source", text="x" * 4000), "done"]),
        plugins=[ToolOutputPreview(threshold_tokens=1, max_bytes=100)],
        context=Context(max_tool_output_chars=256),
    )
    async with app.session() as session:
        result = (await session.run("read")).tool_calls[0][1]
        assert result.spill is None and result.truncation
        assert len(result.text) <= 256 and "Storage budget exceeded." in result.text
        assert result.exit_code == 3 and sum(isinstance(p, ImagePart) for p in result.content) == 1
        assert (
            session.last(SpillCreatedEvent) is None
            and not await session.scope[SessionFiles].entries()
        )


async def test_read_tool_output_is_readonly_has_bounded_schema_and_never_respills():
    model = ScriptedModel([call("source", text="abc" * 1000), "done"])
    app = configure(model, plugins=[ToolOutputPreview(threshold_tokens=1)])
    async with app.session() as session:
        ref = (await session.run("source")).tool_calls[0][1].spill
        model.responses.extend([call("read_tool_output", path=ref.path, offset=1, limit=2), "read"])
        result = (await session.run("range")).tool_calls[0][1]
        assert result.text == "bc" and result.spill is None and result.status == ToolStatus.OK
        schema = next(t for t in model.requests[0].tools if t.name == "read_tool_output").parameters
        assert schema["$defs"]["ReadLimit"]["maximum"] == 16000
        assert schema["$defs"]["FileOffset"]["minimum"] == 0


@pytest.mark.parametrize(
    "options",
    [
        pytest.param({"threshold_tokens": 0}, id="zero-threshold"),
        pytest.param({"max_files": True}, id="boolean-max-files"),
        pytest.param({"max_bytes": -1}, id="negative-max-bytes"),
        pytest.param({"preview_tokens": -1}, id="negative-preview"),
    ],
)
def test_spill_options_are_declarative_and_strict(options):
    with pytest.raises(ValidationError):
        ToolOutputPreview(**options)


async def test_late_canonical_results_do_not_resurrect_a_durably_expired_reference():
    from harnessed.events import ToolCallFinishedEvent

    app = configure(
        ScriptedModel([call("source", text="x" * 1000), "done"]),
        plugins=[ToolOutputPreview(threshold_tokens=8)],
    )
    async with app.session() as session:
        result = (await session.run("source")).tool_calls[0][1]
        await session.log.append(SpillExpiredEvent(result.spill))
        await session.log.append(
            ToolCallFinishedEvent(ToolCall("late-result", id="late-result"), result)
        )
        with pytest.raises(ToolError, match="expired"):
            await session.scope[SpillStore].read(result.spill.path)
    async with app.session() as session:
        assert not await session.scope[SessionFiles].entries()
        with pytest.raises(ToolError, match="expired"):
            await session.scope[SpillStore].read(result.spill.path)
