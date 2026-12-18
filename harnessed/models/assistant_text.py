from dataclasses import dataclass, field

from .messages import AssistantTextPart, TextPartRef


@dataclass
class _Fragments:
    part: TextPartRef
    text: list[str] = field(default_factory=list)


class AssistantTextBuffer:
    def __init__(self) -> None:
        self._parts: dict[int, _Fragments] = {}

    def append(self, text: str, part: TextPartRef | None) -> None:
        if part is None:
            if not text:
                return
            part = TextPartRef(0)
        fragments = self._parts.get(part.index)
        if fragments is None:
            fragments = _Fragments(part)
            self._parts[part.index] = fragments
        elif part.purpose is not None:
            fragments.part = part
        fragments.text.append(text)

    def content(self) -> str | tuple[AssistantTextPart, ...]:
        if not self._parts:
            return ""
        if len(self._parts) == 1 and 0 in self._parts:
            only = self._parts[0]
            if only.part.purpose is None:
                return "".join(only.text)
        return tuple(
            AssistantTextPart("".join(fragments.text), ref=fragments.part)
            for fragments in self._parts.values()
        )
