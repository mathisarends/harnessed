from dataclasses import dataclass

from harnessed.kernel import Bail, Waterfall
from harnessed.models import Message, ToolCall


@dataclass(frozen=True)
class ResolveDelegation(Bail[ToolCall]):
    """Select a registered tool for a loop's task. Return None for unknown targets.

    Resolution only constructs a call. The runtime admits and authorizes it
    before the tool can launch a child.
    """

    target: str
    task: str
    fork: bool = False


@dataclass(frozen=True)
class PrepareDelegation(Waterfall[tuple[Message, ...]]):
    """Filter the admitted conversation before a fork enters a child session."""

    target: str
    task: str
    messages: tuple[Message, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "messages", tuple(self.messages))
