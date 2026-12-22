from __future__ import annotations

import json
from dataclasses import field, replace
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import uuid4

from pydantic import AfterValidator, Field, NonNegativeInt, PositiveInt
from pydantic.dataclasses import dataclass

from harnessed.errors import DeclarationError, RecordError

from .assets import AssetRef
from .values import VALUE_CONFIG, JSONMapping, NonEmptyText, freeze, to_dict


class InputOrigin(StrEnum):
    USER = "user"
    APPLICATION = "application"
    SUBAGENT = "subagent"


class Role(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class ToolStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    DENIED = "denied"
    UNAVAILABLE = "unavailable"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"
    SKIPPED = "skipped"
    UNKNOWN = "unknown"


class DenialSource(StrEnum):
    POLICY = "policy"
    USER = "user"
    REVIEWER = "reviewer"


class ContentKind(StrEnum):
    TEXT = "text"
    IMAGE_URL = "image_url"
    IMAGE_REFERENCE = "image_reference"


class TextPurpose(StrEnum):
    PROGRESS = "progress"
    ANSWER = "answer"


class ImageDetail(StrEnum):
    AUTO = "auto"
    LOW = "low"
    HIGH = "high"
    ORIGINAL = "original"


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class MalformedArguments:
    text: str


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ToolCall:
    __hash__ = None
    name: str
    arguments: JSONMapping = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid4().hex)
    malformed: MalformedArguments | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        if self.malformed is not None and self.arguments:
            raise RecordError("Malformed calls retain raw arguments instead of a parsed object")

    @property
    def command(self) -> str:
        command = self.arguments.get("command")
        if isinstance(command, str):
            return command
        argv = self.arguments.get("argv", ())
        return (
            " ".join(argv)
            if isinstance(argv, tuple) and all(isinstance(a, str) for a in argv)
            else ""
        )


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class SpillRef:
    path: str
    sha256: str


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class OutputTruncation:
    original_chars: PositiveInt
    retained_chars: NonNegativeInt
    max_chars: NonNegativeInt

    def __post_init__(self) -> None:
        if self.retained_chars >= self.original_chars or self.retained_chars > self.max_chars:
            raise RecordError("Invalid tool output truncation sizes")


class Decision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"
    HUMAN = "human"

    def restrict(self, other: Self) -> Self:
        if not isinstance(other, Decision):
            raise DeclarationError("Approval restrictions must return a Decision")
        order = (Decision.ALLOW, Decision.ASK, Decision.HUMAN, Decision.DENY)
        return max(self, other, key=order.index)


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class UserAuthorization(StrEnum):
    UNKNOWN = "unknown"
    IMPLIED = "implied"
    EXPLICIT = "explicit"
    DENIED = "denied"


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ReviewOutcome:
    decision: Decision
    reason: NonEmptyText
    risk: RiskLevel | None = None
    authorization: UserAuthorization | None = None


class ApprovalSource(StrEnum):
    USER = "user"
    REVIEWER = "reviewer"


@dataclass(frozen=True, slots=True, config=VALUE_CONFIG)
class ApprovalResponse:
    decision: Decision
    remember: bool = field(default=False, kw_only=True)
    source: ApprovalSource = field(default=ApprovalSource.USER, kw_only=True)
    review: ReviewOutcome | None = field(default=None, kw_only=True)
    reason: str | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        if self.decision not in (Decision.ALLOW, Decision.DENY):
            raise RecordError("Answer an approval with ALLOW or DENY")
        self._check_remembered()

    def _check_remembered(self) -> None:
        if not self.remember:
            return
        if self.decision is Decision.DENY:
            raise RecordError("Only an allow decision can be remembered")
        if self.source is ApprovalSource.REVIEWER:
            raise RecordError("Reviewer approval applies to one request")


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class TextPart:
    text: str
    type: Literal[ContentKind.TEXT] = ContentKind.TEXT


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class TextPartRef:
    index: NonNegativeInt
    purpose: TextPurpose | None = None


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class AssistantTextPart(TextPart):
    ref: TextPartRef = field(kw_only=True)


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ImagePart:
    url: str
    detail: ImageDetail = ImageDetail.AUTO
    type: Literal[ContentKind.IMAGE_URL] = ContentKind.IMAGE_URL


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ImageReference:
    asset: Annotated[AssetRef, AfterValidator(AssetRef.require_image)]
    detail: ImageDetail = ImageDetail.AUTO
    type: Literal[ContentKind.IMAGE_REFERENCE] = ContentKind.IMAGE_REFERENCE


type ContentPart = Annotated[TextPart | ImagePart | ImageReference, Field(discriminator="type")]
type Content = str | tuple[ContentPart, ...]


def content_text(content: Content) -> str:
    return (
        content
        if isinstance(content, str)
        else "\n".join(part.text for part in content if isinstance(part, TextPart))
    )


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ToolResult:
    content: Content
    status: ToolStatus = ToolStatus.OK
    exit_code: int | None = None
    spill: SpillRef | None = None
    truncation: OutputTruncation | None = None
    denied_by: DenialSource | None = None
    rule_matches: tuple[tuple[str, bool], ...] = ()
    break_chain: bool = field(default=False, kw_only=True)
    revealed_tools: tuple[NonEmptyText, ...] = field(default=(), kw_only=True)

    def __post_init__(self) -> None:
        if len(self._rule_names()) != len(self.rule_matches):
            raise RecordError("Rule matches require unique names")

    @classmethod
    def error(cls, content: str) -> Self:
        return cls(content, ToolStatus.ERROR)

    @classmethod
    def denied(cls, content: str, *, source: DenialSource = DenialSource.POLICY) -> Self:
        return cls(content, ToolStatus.DENIED, denied_by=source)

    @classmethod
    def unavailable(cls, content: str) -> Self:
        return cls(content, ToolStatus.UNAVAILABLE)

    @property
    def is_error(self) -> bool:
        return self.status != ToolStatus.OK or self.exit_code not in (None, 0)

    def with_note(self, text: str) -> Self:
        if isinstance(self.content, str):
            return self.with_text(f"{self.content}\n\n{text}")
        return replace(self, content=(*self.content, TextPart(text)))

    @property
    def text(self) -> str:
        return content_text(self.content)

    def with_text(self, text: str) -> Self:
        if isinstance(self.content, str):
            return replace(self, content=text)
        parts: list[ContentPart] = []
        inserted = False
        for part in self.content:
            if isinstance(part, TextPart):
                if not inserted:
                    parts.append(TextPart(text))
                    inserted = True
            else:
                parts.append(part)
        if not inserted:
            parts.insert(0, TextPart(text))
        return replace(self, content=tuple(parts))

    def _rule_names(self) -> set[str]:
        return {name for name, _ in self.rule_matches}


@dataclass(frozen=True, kw_only=True, config=VALUE_CONFIG, slots=True)
class ProviderState:
    __hash__ = None
    format: NonEmptyText
    version: PositiveInt
    provider: NonEmptyText
    model: NonEmptyText
    data: JSONMapping


class _MessageText:
    @property
    def content(self) -> Content:
        raise NotImplementedError

    @property
    def text(self) -> str:
        return content_text(self.content)


class _PlainMessage(_MessageText):
    @property
    def tool_calls(self) -> tuple[ToolCall, ...]:
        return ()

    @property
    def reasoning(self) -> str:
        return ""

    @property
    def provider_state(self) -> ProviderState | None:
        return None


class _NoCallID:
    @property
    def tool_call_id(self) -> None:
        return None


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class SystemMessage(_PlainMessage, _NoCallID):
    __hash__ = None
    content: str = ""
    id: str = field(default_factory=lambda: uuid4().hex, kw_only=True)
    role: Literal[Role.SYSTEM] = field(default=Role.SYSTEM, kw_only=True)


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class UserMessage(_PlainMessage, _NoCallID):
    __hash__ = None
    content: Content = ""
    id: str = field(default_factory=lambda: uuid4().hex, kw_only=True)
    origin: InputOrigin = field(default=InputOrigin.APPLICATION, kw_only=True)
    role: Literal[Role.USER] = field(default=Role.USER, kw_only=True)


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class AssistantMessage(_MessageText, _NoCallID):
    __hash__ = None
    content: str | tuple[AssistantTextPart, ...] = ""
    tool_calls: tuple[ToolCall, ...] = ()
    reasoning: str = ""
    id: str = field(default_factory=lambda: uuid4().hex, kw_only=True)
    provider_state: ProviderState | None = field(default=None, kw_only=True)
    role: Literal[Role.ASSISTANT] = field(default=Role.ASSISTANT, kw_only=True)

    @property
    def answer_text(self) -> str:
        if isinstance(self.content, str):
            return self.content
        purpose = (
            TextPurpose.ANSWER
            if any(item.ref.purpose is TextPurpose.ANSWER for item in self.content)
            else None
        )
        return "\n".join(item.text for item in self.content if item.ref.purpose is purpose)


@dataclass(frozen=True, config=VALUE_CONFIG, slots=True)
class ToolMessage(_PlainMessage):
    __hash__ = None
    content: Content = ""
    tool_call_id: NonEmptyText = field(kw_only=True)
    status: ToolStatus = field(default=ToolStatus.OK, kw_only=True)
    exit_code: int | None = field(default=None, kw_only=True)
    revealed_tools: tuple[NonEmptyText, ...] = field(default=(), kw_only=True)
    id: str = field(default_factory=lambda: uuid4().hex, kw_only=True)
    role: Literal[Role.TOOL] = field(default=Role.TOOL, kw_only=True)

    @property
    def is_error(self) -> bool:
        return self.status != ToolStatus.OK or self.exit_code not in (None, 0)


# smelt: ignore-next[pydantic/discriminator-name-convention] -- Stored messages use role.
type Message = Annotated[
    SystemMessage | UserMessage | AssistantMessage | ToolMessage, Field(discriminator="role")
]


def user(text: str, *, origin: InputOrigin = InputOrigin.USER) -> UserMessage:
    return UserMessage(text, origin=origin)


def system(text: str) -> SystemMessage:
    return SystemMessage(text)


def result_content(value: object) -> str:
    return (
        value if isinstance(value, str) else json.dumps(to_dict(freeze(value)), ensure_ascii=False)
    )
