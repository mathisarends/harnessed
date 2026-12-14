import logging

from . import events
from .agent import Agent
from .approvals import Approvals
from .auto_review import AutoReview
from .context import (
    Compaction,
    Context,
    ContextStrategy,
    CurrentState,
    ServerSideCompaction,
    TokenEstimates,
)
from .events import SessionStatus
from .events.authoring import event
from .events.turn import FinalStepPolicy
from .kernel import Inject, PluginScope, PluginState, hook, needs, observes
from .models import Decision
from .output import OutputContract
from .output.result import RunResult
from .plugin import Plugin, PluginConfig, Service
from .prompts import Instructions, SystemPrompt
from .runtime.composition import PluginValidation
from .runtime.harness import Harness, SessionRunner
from .runtime.host import AgentBinder, Host
from .runtime.limits import Limits
from .runtime.loop import ActiveTurn, Loop
from .runtime.options import StepSettings
from .runtime.react_loop import ReActLoop
from .runtime.session import Session, Turns
from .runtime.step_limit import StepLimit
from .sessions.attachments import File, Image
from .skills import Skill, SkillSource
from .skills.tools import SkillTools
from .tools import ToolContext, ToolError, tool

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())

# The SDK owns the model-backed reviewer. The approval engine only knows its protocol.
Approvals.reviewer_factory = AutoReview

__all__ = [
    "ActiveTurn",
    "Agent",
    "AgentBinder",
    "Approvals",
    "AutoReview",
    "Compaction",
    "Context",
    "ContextStrategy",
    "CurrentState",
    "Decision",
    "File",
    "FinalStepPolicy",
    "Harness",
    "Host",
    "Image",
    "Inject",
    "Instructions",
    "Limits",
    "Loop",
    "OutputContract",
    "Plugin",
    "PluginConfig",
    "PluginScope",
    "PluginState",
    "PluginValidation",
    "ReActLoop",
    "RunResult",
    "ServerSideCompaction",
    "Service",
    "Session",
    "SessionRunner",
    "SessionStatus",
    "Skill",
    "SkillSource",
    "SkillTools",
    "StepLimit",
    "StepSettings",
    "SystemPrompt",
    "TokenEstimates",
    "ToolContext",
    "ToolError",
    "Turns",
    "event",
    "events",
    "hook",
    "needs",
    "observes",
    "tool",
]
