from pydantic import BaseModel

from harnessed.kernel import PluginScope, needs
from harnessed.plugin import Plugin
from harnessed.tools import (
    EnvelopePosition,
    EnvelopeSelector,
    InvalidEnvelope,
    ToolRegistry,
    envelope_models,
    envelope_selector,
)


class CallEnvelope(Plugin):
    registry = needs(ToolRegistry)

    def __init__(
        self,
        model: type[BaseModel],
        *,
        select: EnvelopeSelector | None = None,
        on_invalid: InvalidEnvelope = InvalidEnvelope.DROP,
        position: EnvelopePosition = EnvelopePosition.LEADING,
        name: str | None = None,
    ) -> None:
        super().__init__(name=name)
        (self._model,) = envelope_models((model,))
        self._select = envelope_selector(select)
        self._on_invalid = InvalidEnvelope(on_invalid)
        self._position = EnvelopePosition(position)

    async def setup(self, scope: PluginScope) -> None:
        self.registry.envelope(
            self._model,
            select=self._select,
            on_invalid=self._on_invalid,
            position=self._position,
            owner=scope,
        )
