from typing import TYPE_CHECKING, override

import harnessed.events as event_types
from harnessed.kernel import PluginScope, needs
from harnessed.plugin import Plugin
from harnessed.sessions.log import SessionLog


class LatestObservationOnly(Plugin):
    """Explicitly retain only the latest unchanged observation per source.

    Replacing a snapshot changes the request prefix. Omit this plugin to retain
    snapshots until compaction and preserve their text and images together.
    """

    emits = (event_types.Observation.PolicyAppliedEvent,)
    if TYPE_CHECKING:
        ObservationPolicyAppliedEvent = event_types.Observation.PolicyAppliedEvent

    session = needs(SessionLog)

    _previous: int | None

    @override
    async def setup(self, scope: PluginScope) -> None:
        previous = self.session.last(event_types.Observation.PolicyAppliedEvent)
        self._previous = previous.max_observations if previous is not None else None
        await self.session.append(event_types.Observation.PolicyAppliedEvent(1))

    @override
    async def teardown(self, scope: PluginScope) -> None:
        await self.session.append(event_types.Observation.PolicyAppliedEvent(self._previous))
