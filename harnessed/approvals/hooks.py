from dataclasses import dataclass

from harnessed.events import Approval
from harnessed.kernel import Bail
from harnessed.models import ApprovalResponse, Decision, ToolCall
from harnessed.sessions import SessionContext


@dataclass(frozen=True)
class RequestApproval(Bail[ApprovalResponse | Decision]):
    request: Approval.RequestedEvent
    session: SessionContext

    @property
    def call(self) -> ToolCall:
        return self.request.call

    @property
    def reason(self) -> str:
        return self.request.reason
