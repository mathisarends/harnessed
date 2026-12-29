from __future__ import annotations

from typing import TYPE_CHECKING

from harnessed.errors import ProviderError

if TYPE_CHECKING:
    from openai.types.live import ErrorEvent


class LiveCommandError(ProviderError):
    def __init__(self, event: ErrorEvent) -> None:
        super().__init__(event.error.message)
        self.event = event
