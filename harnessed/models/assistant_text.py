from .messages import AssistantTextPart, TextPartRef


class AssistantTextBuffer:
    def __init__(self) -> None:
        self._refs: dict[int, TextPartRef] = {}
        self._text: dict[int, list[str]] = {}

    def append(self, text: str, part: TextPartRef | None) -> None:
        if part is None:
            if not text:
                return
            part = TextPartRef(0)
        if part.index not in self._refs or part.purpose is not None:
            self._refs[part.index] = part
        self._text.setdefault(part.index, []).append(text)

    def content(self) -> str | tuple[AssistantTextPart, ...]:
        if not self._refs:
            return ""
        if len(self._refs) == 1 and 0 in self._refs and self._refs[0].purpose is None:
            return "".join(self._text[0])
        return tuple(
            AssistantTextPart("".join(self._text[index]), ref=ref)
            for index, ref in self._refs.items()
        )
