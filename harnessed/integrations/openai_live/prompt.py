from collections.abc import Sequence

from harnessed.models import ToolCall, ToolDefinition
from harnessed.plugin import PluginConfig

ANSWER_INSTRUCTIONS = (
    "You are answering in a live voice conversation. The user's words reach you as speech "
    "transcripts, which can contain mistakes, unfinished phrases and later corrections. "
    "Go by the latest wording and ask when a detail you need is unclear. "
    "A voice transcript also shows what the voice said to the user on your behalf. "
    "Your answer is spoken aloud: use the user's language, one to three short sentences "
    "and no Markdown, lists or links. Report an action as done only after its tool confirmed it."
)
_CAPABILITY_LIMIT_CHARS = 200
_DELEGATION = """\
Delegate to the backend when:
- The user asks for something these tools can look up or do.
- The user corrects, extends or cancels a request the backend works on.
- The answer depends on facts, records or earlier messages you do not have.

Do not delegate when:
- The user greets you, makes small talk or asks you to repeat something.
- A needed detail is missing and you can ask for it yourself.

Delegate to the backend before giving an answer that depends on backend work. \
Do not guess the result while waiting, and never claim an action succeeded before \
the backend confirms it. When the backend reports that an action waits for approval, \
tell the user to confirm it in the app. A spoken yes does not approve it."""


class VoiceInstructions(PluginConfig):
    persona: str = (
        "You are a friendly voice assistant. Speak naturally, keep it short "
        "and answer in the user's language."
    )
    backchannels: str = "Use brief acknowledgements only when they help the user."
    interruptions: str = "Stop speaking when the user interrupts and listen to the new request."
    capabilities: str | None = None
    delegation: str = _DELEGATION

    def render(self, tools: Sequence[ToolDefinition]) -> str:
        capabilities = _describe(tools) if self.capabilities is None else self.capabilities
        delegation = _join(_label("Backend tools:\n", capabilities), self.delegation)
        return _join(
            self.persona,
            _label("Backchannel policy: ", self.backchannels),
            _label("Interruption policy: ", self.interruptions),
            _label("Delegation policy:\n", delegation),
        )


class Announcements(PluginConfig):
    approval: str = "The action '{action}' waits for approval in the app before it can run."
    unfinished: str = (
        "I could not finish this request. Some steps may already have run, "
        "so do not report it as done. Offer to try again."
    )
    not_heard: str = "I did not catch the request. Please say it again."
    video_unavailable: str = "I couldn't see the full image. Please show it again."

    def for_approval(self, call: ToolCall) -> str:
        return self.approval.replace("{action}", call.name)


def _describe(tools: Sequence[ToolDefinition]) -> str:
    if not tools:
        return "- Answers questions with the backend's own knowledge."
    return "\n".join(_capability(tool) for tool in tools)


def _capability(tool: ToolDefinition) -> str:
    summary = tool.description.strip().partition("\n")[0][:_CAPABILITY_LIMIT_CHARS]
    return f"- {tool.name}: {summary}" if summary else f"- {tool.name}"


def _label(heading: str, text: str) -> str:
    return f"{heading}{text}" if text.strip() else ""


def _join(*sections: str) -> str:
    return "\n\n".join(section.strip() for section in sections if section.strip())
