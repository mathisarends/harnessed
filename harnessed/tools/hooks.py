from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from harnessed.kernel import Waterfall
from harnessed.models import Decision, ToolCall, ToolResult

from .info import ToolEnvelope, ToolInfo
from .policy import OutputLimit, OutputLimitSetting
from .references import ToolSelector

if TYPE_CHECKING:
    from harnessed.sessions import SessionContext


@dataclass(frozen=True)
class _PlannedTool:
    """Selector matching shared by the hooks around one planned tool call."""

    tool: ToolInfo | None = field(default=None, kw_only=True)

    def matches(self, selector: ToolSelector) -> bool:
        """Whether the planned registration matches; unknown tool names never match."""
        return self.tool is not None and self.tool.matches(selector)


@dataclass(frozen=True)
class ExecuteTool(_PlannedTool, Waterfall[ToolResult]):
    call: ToolCall
    session: SessionContext
    envelope: ToolEnvelope = field(default=ToolEnvelope(), kw_only=True)


@dataclass(frozen=True)
class Denial:
    """Deny a call from a ToolPolicy hook and tell the model why.

    The reason becomes the content of the denied tool result, so it should say
    what the model can do instead. ``Decision.DENY`` sends a generic text.
    """

    reason: str

    def __post_init__(self) -> None:
        if not self.reason.strip():
            raise ValueError("A denial needs a reason")


@dataclass(frozen=True)
class ToolPolicy(_PlannedTool, Waterfall[Decision | Denial]):
    """Authorize one planned call: allow it, ask for approval or deny it.

    Return a ``Denial`` instead of ``Decision.DENY`` to give the model a reason.
    A handler that inspects ``await next_()`` sees either form of a denial.
    """

    call: ToolCall
    session: SessionContext
    envelope: ToolEnvelope = field(default=ToolEnvelope(), kw_only=True)


@dataclass(frozen=True)
class ReviewToolResult(_PlannedTool, Waterfall[ToolResult]):
    call: ToolCall
    result: ToolResult
    session: SessionContext
    output_limit: OutputLimitSetting = field(default=OutputLimit.INHERIT, kw_only=True)
    envelope: ToolEnvelope = field(default=ToolEnvelope(), kw_only=True)
