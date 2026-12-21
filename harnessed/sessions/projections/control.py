from dataclasses import dataclass

from harnessed.events import ControlState


@dataclass(frozen=True, slots=True)
class RunControl:
    state: ControlState = ControlState.ACTIVE
    keep_inbox: bool = False

    @property
    def paused(self) -> bool:
        return self.state in (ControlState.PAUSING, ControlState.PAUSED)

    @property
    def stopped(self) -> bool:
        return self.state in (ControlState.STOPPING, ControlState.ABORTING, ControlState.STOPPED)
