from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from harnessed.errors import ConfigError
from harnessed.kernel import Waterfall
from harnessed.models import Decision, ToolCall, ToolResult

from .info import ToolEnvelope, ToolInfo
from .policy import OutputLimit, OutputLimitSetting
from .references import ToolSelector

if TYPE_CHECKING:
    from harnessed.sessions import SessionContext


@dataclass(frozen=True, slots=True)
class _PlannedTool:
    tool: ToolInfo | None = field(default=None, kw_only=True)

    def matches(self, selector: ToolSelector) -> bool:
        return self.tool is not None and self.tool.matches(selector)


@dataclass(frozen=True, slots=True)
class ExecuteTool(_PlannedTool, Waterfall[ToolResult]):
    call: ToolCall
    session: SessionContext
    envelope: ToolEnvelope = field(default=ToolEnvelope(), kw_only=True)


@dataclass(frozen=True, slots=True)
class Denial:
    reason: str

    def __post_init__(self) -> None:
        if not self.reason.strip():
            raise ConfigError("A denial needs a reason")


@dataclass(frozen=True, slots=True)
class ToolPolicy(_PlannedTool, Waterfall[Decision | Denial]):
    call: ToolCall
    session: SessionContext
    envelope: ToolEnvelope = field(default=ToolEnvelope(), kw_only=True)


@dataclass(frozen=True, slots=True)
class ReviewToolResult(_PlannedTool, Waterfall[ToolResult]):
    call: ToolCall
    result: ToolResult
    session: SessionContext
    output_limit: OutputLimitSetting = field(default=OutputLimit.INHERIT, kw_only=True)
    envelope: ToolEnvelope = field(default=ToolEnvelope(), kw_only=True)
