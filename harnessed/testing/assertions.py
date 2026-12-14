from __future__ import annotations

from typing import TYPE_CHECKING

from harnessed.models import ToolCall, ToolResult
from harnessed.models.values import freeze

if TYPE_CHECKING:
    from harnessed.output.result import RunResult


def assert_tool_called(  # smelt: ignore[typing/implicit-keyword-contract] -- Tools name them.
    result: RunResult, name: str, /, **arguments
) -> tuple[ToolCall, ToolResult]:
    """Return a matching call/result pair or report the observed calls."""
    arguments = freeze(arguments)
    for tool_call, tool_result in result.tool_calls:
        if tool_call.name == name and all(
            tool_call.arguments.get(key) == value for key, value in arguments.items()
        ):
            return tool_call, tool_result
    observed = [(call.name, dict(call.arguments)) for call, _ in result.tool_calls]
    raise AssertionError(f"Expected {name} with {arguments}; observed {observed}")
