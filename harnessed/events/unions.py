from typing import Annotated, get_args

from pydantic import Field

from .approvals import Approval
from .base import DurableEvent
from .compaction import Compaction
from .inbox import Inbox
from .messages import Message, Plugin
from .model import Model
from .observations import Observation, Spill
from .output import Output
from .session import Session
from .subagents import Subagent
from .tools import Tool
from .turn import Step, Turn

type LogEvent = Annotated[
    (
        Session.ControlChangedEvent
        | Approval.RequestedEvent
        | Approval.ResolvedEvent
        | Approval.RevokedEvent
        | Tool.PolicyAppliedEvent
        | Tool.ExecutionStartedEvent
        | Tool.ExecutionFinishedEvent
        | Inbox.AddedEvent
        | Inbox.RemovedEvent
        | Turn.StartedEvent
        | Step.StartedEvent
        | Step.ActionEvent
        | Message.SystemEvent
        | Message.UserEvent
        | Message.AppendedEvent
        | Plugin.ValueChangedEvent
        | Observation.RecordedEvent
        | Observation.IncludedEvent
        | Model.RequestedEvent
        | Model.RequestFailedEvent
        | Model.UsageRecordedEvent
        | Model.CacheMetricsEvent
        | Compaction.AppliedEvent
        | Observation.PolicyAppliedEvent
        | Spill.CreatedEvent
        | Spill.ExpiredEvent
        | Message.AssistantEvent
        | Tool.CallRequestedEvent
        | Tool.CallFinishedEvent
        | Tool.ProgressEvent
        | Step.EndedEvent
        | Turn.EndedEvent
        | Output.ValidatedEvent
        | Output.ValidationFailedEvent
        | Subagent.LinkedEvent
        | Subagent.StartedEvent
        | Subagent.FinishedEvent
        | Subagent.ApprovalRequestedEvent
        | Subagent.UpdatedEvent
        | Subagent.MessageSentEvent
    ),
    Field(discriminator="type"),
]


SESSION_EVENT_TYPES: dict[str, type[DurableEvent]] = {
    kind.type: kind for kind in get_args(get_args(LogEvent.__value__)[0])
}
