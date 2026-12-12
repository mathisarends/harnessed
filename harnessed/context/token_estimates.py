from dataclasses import replace
from typing import override

from harnessed.events import ModelRequestedEvent, ModelUsageRecordedEvent
from harnessed.kernel import PluginScope, PluginSpec, hook
from harnessed.models.model import UsagePurpose
from harnessed.plugin import Plugin
from harnessed.sessions.hooks import SessionAppended

from .tokens import CalibratedTokenCounter, TokenCounter


class TokenEstimates(Plugin):
    """Provide the session's token counter: local estimates, calibrated per session.

    Every reported input token count corrects the estimates that follow.
    ``Agent`` lists this plugin. ``Service(TokenCounter, value)`` listed after
    it replaces the counter, for example with a provider's exact one.
    """

    @override
    async def setup(self, scope: PluginScope) -> None:
        self._counter = CalibratedTokenCounter()
        scope.provide(TokenCounter, self._counter)

    @hook(SessionAppended)
    async def calibrate(self, event: SessionAppended) -> None:
        usage = event.event
        if not isinstance(usage, ModelUsageRecordedEvent) or usage.purpose != UsagePurpose.RESPONSE:
            return
        request = event.log.last(ModelRequestedEvent)
        if request is not None:
            self._counter.calibrate(request.request, usage.usage.input_tokens)

    @override
    def _as_plugin_spec(self) -> PluginSpec:
        spec = super()._as_plugin_spec()
        return replace(spec, provides=(TokenCounter,))
