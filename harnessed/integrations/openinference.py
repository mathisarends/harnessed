import base64
import binascii
import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import NamedTuple, NotRequired, TypedDict

from pydantic import JsonValue

from harnessed.errors import DeclarationError
from harnessed.models import (
    ContentPart,
    ImagePart,
    ImageReference,
    JSONMapping,
    JSONValue,
    Message,
    TextPart,
)

type AttributeScalar = str | bool | int | float


class TraceImage(NamedTuple):
    url: str | None
    size_bytes: int
    redacted: bool = False


class PortableToolCall(TypedDict):
    id: str
    name: str
    arguments: JSONMapping


class PortableMessage(TypedDict):
    role: str
    content: str | list[dict[str, str]]
    tool_calls: NotRequired[list[PortableToolCall]]
    tool_call_id: NotRequired[str]
    validated_output: NotRequired[JSONValue]


class LimitedText(NamedTuple):
    text: str
    truncated: bool


class MessageFingerprint(NamedTuple):
    role: str
    text: str
    tool_call_id: str | None
    tool_calls: tuple[str, ...]
    images: tuple[str, ...]


def limit_text(value: str, limit: int) -> LimitedText:
    if len(value) <= limit:
        return LimitedText(value, truncated=False)
    return LimitedText(
        f"{value[:limit]}… [truncated, original length {len(value)}]", truncated=True
    )


def portable_message(message: Message, images: dict[str, TraceImage]) -> PortableMessage:
    content: str | list[dict[str, str]]
    if isinstance(message.content, str):
        content = message.content
    else:
        content = [portable_part(part, images) for part in message.content]
    value: PortableMessage = {"role": message.role.value, "content": content}
    if message.tool_calls:
        value["tool_calls"] = [
            {"id": call.id, "name": call.name, "arguments": call.arguments}
            for call in message.tool_calls
        ]
    if message.tool_call_id is not None:
        value["tool_call_id"] = message.tool_call_id
    return value


def portable_part(part: ContentPart, images: dict[str, TraceImage]) -> dict[str, str]:
    match part:
        case TextPart():
            return {"type": "text", "text": part.text}
        case ImagePart():
            image_id, image = _url_image(part.url)
        case ImageReference():
            image_id = part.asset.sha256
            image = TraceImage(None, part.asset.size_bytes)
    images.setdefault(image_id, image)
    return {"type": "image", "image": image_id}


def _fingerprint(message: Message) -> MessageFingerprint:
    images: list[str] = []
    if not isinstance(message.content, str):
        for part in message.content:
            match part:
                case ImageReference():
                    images.append(part.asset.sha256)
                case ImagePart():
                    images.append(f"{len(part.url)}:{hash(part.url)}")
                case TextPart():
                    pass
    call_ids = tuple(call.id for call in message.tool_calls)
    return MessageFingerprint(
        message.role.value,
        message.text,
        message.tool_call_id,
        call_ids,
        tuple(images),
    )


class ConversationExport:
    def __init__(self) -> None:
        self._exported: list[MessageFingerprint] = []
        self._image_spans: dict[str, str] = {}

    def advance(self, messages: Sequence[Message], *, full: bool) -> int:
        current = [_fingerprint(message) for message in messages]
        inherited = 0
        if not full:
            for previous, message in zip(self._exported, current, strict=False):
                if previous != message:
                    break
                inherited += 1
        self._exported = current
        return inherited

    def seen(self, message: Message) -> None:
        self._exported.append(_fingerprint(message))

    def first_span(self, image_id: str) -> str | None:
        return self._image_spans.get(image_id)

    def record_images(self, spans: Mapping[str, str]) -> None:
        self._image_spans.update(spans)


class MessageAttributes:
    def __init__(
        self,
        *,
        text_limit: int,
        image_limit: int,
        images: Mapping[str, TraceImage],
        conversation: ConversationExport,
        span_id: str,
    ) -> None:
        self._text_limit = text_limit
        self._image_limit = image_limit
        self._images = images
        self._conversation = conversation
        self._span_id = span_id
        self._attributes: dict[str, AttributeScalar] = {}
        self._claimed: dict[str, str] = {}
        self._truncated = False
        self._omitted = 0
        self._image_urls_redacted = 0

    @property
    def truncated(self) -> bool:
        return self._truncated or self._omitted > 0

    @property
    def omitted(self) -> int:
        return self._omitted

    @property
    def image_urls_redacted(self) -> int:
        return self._image_urls_redacted

    def messages(
        self, prefix: str, value: JsonValue, *, budget: int | None = None
    ) -> dict[str, AttributeScalar]:
        if not isinstance(value, list):
            raise DeclarationError("Trace messages must be a list")
        kept = len(value) if budget is None else self._fitting(prefix, value, budget)
        self._omitted = len(value) - kept
        for index, message in enumerate(value[self._omitted :]):
            self._message(f"{prefix}.{index}.message", message)
        return dict(self._attributes)

    def commit(self) -> None:
        self._conversation.record_images(self._claimed)

    def json(self, value: JsonValue) -> str:
        return self.text(json.dumps(value, ensure_ascii=False, allow_nan=False))

    def text(self, value: str) -> str:
        limited = limit_text(value, self._text_limit)
        self._truncated = self._truncated or limited.truncated
        return limited.text

    def _fitting(self, prefix: str, messages: list[JsonValue], budget: int) -> int:
        scratch = MessageAttributes(
            text_limit=self._text_limit,
            image_limit=self._image_limit,
            images=self._images,
            conversation=self._conversation,
            span_id=self._span_id,
        )
        kept = 0
        for message in reversed(messages):
            scratch._message(f"{prefix}.{kept}.message", message)
            if len(scratch._attributes) > budget:
                break
            kept += 1
        return kept

    def _message(self, prefix: str, message: JsonValue) -> None:
        if not isinstance(message, dict) or not isinstance(role := message.get("role"), str):
            raise DeclarationError("Trace messages must be objects with a role")
        self._attributes[f"{prefix}.role"] = role
        match message.get("content"):
            case str() as text:
                self._attributes[f"{prefix}.content"] = self.text(text)
            case list() as parts:
                for index, part in enumerate(parts):
                    self._part(f"{prefix}.contents.{index}.message_content", part)
            case None:
                pass
            case _:
                raise DeclarationError("Trace message content must be text or a part list")
        if isinstance(call_id := message.get("tool_call_id"), str):
            self._attributes[f"{prefix}.tool_call_id"] = call_id
        calls = message.get("tool_calls", [])
        if not isinstance(calls, list):
            raise DeclarationError("Trace tool calls must be a list")
        for index, call in enumerate(calls):
            self._tool_call(f"{prefix}.tool_calls.{index}.tool_call", call)

    def _part(self, prefix: str, part: JsonValue) -> None:
        if not isinstance(part, dict):
            raise DeclarationError("Trace content parts must be objects")
        match part.get("type"), part.get("text"), part.get("image"):
            case "text", str() as text, _:
                self._attributes[f"{prefix}.type"] = "text"
                self._attributes[f"{prefix}.text"] = self.text(text)
            case "image", _, str() as image_id:
                url, placeholder = self._image(image_id)
                if url is not None:
                    self._attributes[f"{prefix}.type"] = "image"
                    self._attributes[f"{prefix}.image.image.url"] = url
                else:
                    self._attributes[f"{prefix}.type"] = "text"
                    self._attributes[f"{prefix}.text"] = placeholder
            case _:
                raise DeclarationError("Trace content parts must be text or image stand-ins")

    def _image(self, image_id: str) -> tuple[str | None, str]:
        image = self._images.get(image_id)
        if image is not None and image.redacted:
            self._image_urls_redacted += 1
            return None, "[image omitted because its URL contains a registered secret]"
        if image is None or image.url is None:
            return None, f"[image {image_id}, data unavailable to the tracer]"
        if image.size_bytes > self._image_limit:
            return None, (
                f"[image {image_id}, {image.size_bytes} bytes exceeds the "
                f"{self._image_limit}-byte trace image limit]"
            )
        first = self._conversation.first_span(image_id) or self._claimed.get(image_id)
        if first is not None:
            return None, f"[image {image_id}, first sent in span {first}]"
        self._claimed[image_id] = self._span_id
        return image.url, ""

    def _tool_call(self, prefix: str, call: JsonValue) -> None:
        if not isinstance(call, dict):
            raise DeclarationError("Trace tool calls must be objects")
        if isinstance(call_id := call.get("id"), str):
            self._attributes[f"{prefix}.id"] = call_id
        if isinstance(name := call.get("name"), str):
            self._attributes[f"{prefix}.function.name"] = name
        if "arguments" in call:
            self._attributes[f"{prefix}.function.arguments"] = self.json(call["arguments"])


def _url_image(url: str) -> tuple[str, TraceImage]:
    header, separator, encoded = url.partition(",")
    if url.startswith("data:") and separator and header.endswith(";base64"):
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            pass
        else:
            return hashlib.sha256(data).hexdigest(), TraceImage(url, len(data))
    encoded_url = url.encode()
    return hashlib.sha256(encoded_url).hexdigest(), TraceImage(url, len(encoded_url))
