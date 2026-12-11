import json
from collections.abc import Iterator
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Self

from harnessed.models import AssistantMessage, ToolMessage, UserMessage
from harnessed.models.values import to_dict

from .responders import ApprovalReviewRequest

_CONVERSATION_BUDGET_CHARS = 12_000
_TOOL_BUDGET_CHARS = 8_000
_MESSAGE_LIMIT_CHARS = 2_000
_TOOL_LIMIT_CHARS = 1_000


class _Speaker(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"
    APPLICATION = "application"
    SUBAGENT = "subagent"


@dataclass(frozen=True, slots=True)
class _TranscriptEntry:
    role: _Speaker
    text: str

    def bounded(self) -> Self:
        limit = _TOOL_LIMIT_CHARS if self.role is _Speaker.TOOL else _MESSAGE_LIMIT_CHARS
        if len(self.text) <= limit:
            return self
        return replace(self, text=f"{self.text[: limit - 1]}…")


@dataclass(frozen=True, slots=True)
class ReviewTranscript:
    entries: tuple[_TranscriptEntry, ...]
    omitted_entries: int

    def includes_instructions(self, instructions: tuple[str, ...]) -> bool:
        retained = tuple(entry.text for entry in self.entries if entry.role is _Speaker.USER)
        return retained == instructions

    def as_text(self) -> str:
        """Render the transcript supplied to written policies and application callbacks."""
        lines = [f"{entry.role}: {entry.text}" for entry in self.entries]
        if self.omitted_entries:
            lines.append("[Some conversation entries were omitted.]")
        return "\n".join(lines)


def review_transcript(request: ApprovalReviewRequest) -> ReviewTranscript:
    entries = tuple(entry.bounded() for entry in _transcript_entries(request))
    recent = range(len(entries) - 1, -1, -1)
    users = [index for index, entry in enumerate(entries) if entry.role is _Speaker.USER]
    assistants = [index for index in recent if entries[index].role is _Speaker.ASSISTANT]
    tools = [
        index
        for index in recent
        if entries[index].role in (_Speaker.TOOL, _Speaker.APPLICATION, _Speaker.SUBAGENT)
    ]
    conversation = [*users[:1], *reversed(users[1:]), *assistants]
    selected = _select_entries(entries, conversation, budget=_CONVERSATION_BUDGET_CHARS)
    selected.update(_select_entries(entries, tools, budget=_TOOL_BUDGET_CHARS))
    retained = tuple(entries[index] for index in sorted(selected))
    return ReviewTranscript(retained, len(entries) - len(retained))


def _transcript_entries(request: ApprovalReviewRequest) -> Iterator[_TranscriptEntry]:
    pending_id = request.approval.call.id
    for entry in request.history:
        message = entry.message
        match message:
            case UserMessage() if entry.is_input and message.text:
                yield _TranscriptEntry(_Speaker(message.origin), message.text)
            case AssistantMessage():
                if message.text:
                    yield _TranscriptEntry(_Speaker.ASSISTANT, message.text)
                for call in message.tool_calls:
                    if call.id != pending_id:
                        arguments = json.dumps(to_dict(call.arguments), ensure_ascii=False)
                        yield _TranscriptEntry(
                            _Speaker.TOOL, f"{call.name} [{call.id}] {arguments}"
                        )
            case ToolMessage():
                yield _TranscriptEntry(
                    _Speaker.TOOL,
                    f"result [{message.tool_call_id}] ({message.status}) {message.text}",
                )


def _select_entries(
    entries: tuple[_TranscriptEntry, ...], priorities: list[int], *, budget: int
) -> set[int]:
    selected: set[int] = set()
    for index in priorities:
        entry = entries[index]
        # Account for the role label, its separator and the newline in the text form.
        cost = len(entry.role) + len(entry.text) + 3
        if cost <= budget:
            selected.add(index)
            budget -= cost
    return selected
