from dataclasses import dataclass

from harnessed.events import ApprovalRequestedEvent
from harnessed.kernel import Bail
from harnessed.models import ApprovalResponse, Decision, ToolCall
from harnessed.sessions import SessionContext


@dataclass(frozen=True, slots=True)
class RequestApproval(Bail[ApprovalResponse | Decision]):
    request: ApprovalRequestedEvent
    session: SessionContext

    @property
    def call(self) -> ToolCall:
        return self.request.call

    @property
    def reason(self) -> str:
        return self.request.reason
