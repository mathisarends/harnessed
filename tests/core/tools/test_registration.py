import logging

import pytest

from harnessed.errors import ToolNameConflict
from harnessed.kernel import Scope
from harnessed.models import ToolCall
from harnessed.prompts import SystemPromptStore
from harnessed.tools import ToolError, ToolRegistry
from harnessed.tools.parameters import DisabledToolParameterError


async def test_explicit_owner_controls_tool_and_prompt_lifetime():
    async with Scope() as root:
        owner = root.extend()
        registry, prompt = ToolRegistry(root), SystemPromptStore(root)

        @registry.tool(owner=owner)
        async def selected() -> str:
            return "selected"

        prompt.fixed("selected", owner=owner)
        assert registry.definitions and await prompt.render() == "selected"
        await owner.aclose()
        assert registry.definitions == () and await prompt.render() == ""


async def test_duplicate_tool_names_fail_unless_override_is_explicit():
    async with Scope() as scope:
        registry = ToolRegistry(scope)

        def original() -> str:
            return "original"

        registry.register(original, name="lookup")
        with pytest.raises(ToolNameConflict, match="override=True"):
            registry.register(original, name="lookup")
        remove = registry.register(lambda: "replacement", name="lookup", override=True)
        assert (await registry.execute(ToolCall("lookup"))).content == "replacement"
        await remove()
        assert (await registry.execute(ToolCall("lookup"))).content == "original"


async def test_tool_errors_redact_secrets_but_preserve_explicit_safe_messages(caplog):
    async with Scope() as scope:
        registry = ToolRegistry(scope)

        @registry.tool
        def broken() -> str:
            raise RuntimeError("postgres://secret:password@internal/database")

        @registry.tool
        def expected() -> str:
            raise ToolError("Choose an existing project.")

        assert (await registry.execute(ToolCall("broken"))).content == "broken failed: RuntimeError"
        assert (
            await registry.execute(ToolCall("expected"))
        ).content == "Choose an existing project."
        assert "postgres://secret" in caplog.text


@pytest.mark.parametrize(
    ("error", "level", "message"),
    [
        (
            ToolError("Choose a project."),
            logging.INFO,
            "Tool lookup rejected the call: Choose a project.",
        ),
        (
            DisabledToolParameterError("Disabled field."),
            logging.INFO,
            "Tool lookup rejected the call: Disabled field.",
        ),
        (TimeoutError(), logging.WARNING, "Tool lookup timed out"),
        (RuntimeError("bug"), logging.ERROR, "Tool lookup failed"),
    ],
)
async def test_tool_error_logging_with_custom_formatter(caplog, error, level, message):
    async with Scope() as scope:
        registry = ToolRegistry(scope)

        @registry.tool
        def lookup() -> str:
            raise error

        with caplog.at_level(logging.INFO, logger="harnessed.tools.registry"):
            result = await registry.execute(
                ToolCall("lookup"),
                error_formatter=lambda call, exc: f"{call.name}: {type(exc).__name__}",
            )

        assert result.content == f"lookup: {type(error).__name__}"
        (record,) = [rec for rec in caplog.records if rec.name == "harnessed.tools.registry"]
        assert (record.levelno, record.getMessage()) == (level, message)
        if level == logging.ERROR:
            assert (
                record.exc_info and record.exc_info[1] is error and record.exc_info[2] is not None
            )
        else:
            assert record.exc_info is None
