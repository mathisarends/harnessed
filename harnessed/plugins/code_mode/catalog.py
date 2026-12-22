from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from difflib import get_close_matches

from harnessed.tools import OfferedTool
from harnessed.tools.directory import ToolSearchSource

from .signatures import SIGNATURE_FUNCTION, Signature, function_name, render_signature

_SOURCE = "code_mode"
_INTRODUCTION = (
    "# Functions for run_code\n\n"
    "These functions exist only inside scripts that you run with run_code; they are not tools "
    "of their own. Await each call and pass its arguments by keyword. Results have the declared "
    "types, where a TypedDict is a plain dict."
)


@dataclass(frozen=True, slots=True)
class ScriptFunction:
    __hash__ = None

    name: str
    tool: OfferedTool
    signature: Signature

    @property
    def tool_name(self) -> str:
        return self.tool.info.definition.name

    @property
    def deferred(self) -> bool:
        return self.tool.info.definition.deferred


class ScriptCatalog:
    def __init__(
        self, tools: Iterable[OfferedTool], *, direct: Iterable[str], max_chars: int
    ) -> None:
        self.functions: dict[str, ScriptFunction] = {}
        self._direct = frozenset(direct)
        self._max_chars = max_chars
        self._groups = _grouped(tools, self.functions)
        self._names = {item.tool_name: name for name, item in self.functions.items()}

    def __contains__(self, tool_name: str) -> bool:
        return tool_name in self._names

    def sections(self) -> dict[str, str]:
        if not self.functions:
            return {}
        available = self._max_chars
        shown: dict[str, str] = {}
        for group in sorted(self._groups, key=lambda group: group.size):
            text = group.render(available)
            available -= len(text)
            shown[group.title] = text
        sections = {f"{_SOURCE}:{group.title}": shown[group.title] for group in self._groups}
        return {_SOURCE: _INTRODUCTION, **sections}

    def describe(self, tool_names: Iterable[str]) -> str:
        return "\n".join(self.functions[self._names[name]].signature.text for name in tool_names)

    def signature(self, name: str) -> str | None:
        function = self.functions.get(name)
        return function.signature.text if function is not None else None

    def hint(self, name: str) -> str | None:
        if name in self._direct:
            return f"{name} is not available in scripts. Call it as a tool of its own."
        matches = get_close_matches(name, self.functions, n=3)
        if not matches:
            return None
        signatures = "\n".join(self.functions[match].signature.text for match in matches)
        return f"Similar functions:\n{signatures}"


class _Group:
    def __init__(self, source: ToolSearchSource, tools: Sequence[OfferedTool]) -> None:
        self.title = source.name
        self._heading = f"## {source.name}"
        if source.description:
            self._heading += f": {source.description}"
        self._tools = tools
        self._types: dict[str, str] = {}
        self._functions: list[ScriptFunction] = []

    @property
    def size(self) -> int:
        texts = (item.signature.function for item in self._functions if not item.deferred)
        return sum(len(text) + 1 for text in (*texts, *self._types.values()))

    def name_functions(self, functions: dict[str, ScriptFunction]) -> None:
        for tool in self._tools:
            name = function_name(tool.info.definition.name, functions)
            function = ScriptFunction(name, tool, self._signature(name, tool))
            functions[name] = function
            self._functions.append(function)

    def render(self, available: int) -> str:
        lines = [self._heading]
        types: dict[str, str] = {}
        omitted: list[str] = []
        available -= len(self._heading)
        for function in self._functions:
            if function.deferred:
                continue
            added = {
                name: text for name, text in function.signature.types.items() if name not in types
            }
            size = _size((function.signature.function, *added.values()))
            if size > available:
                omitted.append(function.name)
                continue
            available -= size
            types.update(added)
            lines.append(function.signature.function)
        lines.extend(types.values())
        if omitted:
            lines.append(
                f"+{len(omitted)} more, shown by "
                f'print({SIGNATURE_FUNCTION}("name")): {", ".join(omitted)}'
            )
        deferred = [function.name for function in self._functions if function.deferred]
        if deferred:
            lines.append(_deferred(deferred, available))
        return "\n".join(lines)

    def _signature(self, name: str, tool: OfferedTool) -> Signature:
        definition = tool.info.definition
        avoid: set[str] = set()
        while True:
            signature = render_signature(
                name,
                definition.parameters,
                tool.returns,
                description=definition.description,
                avoid=avoid,
            )
            clashes = {
                title
                for title, text in signature.types.items()
                if self._types.get(title, text) != text
            }
            if not clashes:
                self._types.update(signature.types)
                return signature
            avoid |= clashes


def _grouped(tools: Iterable[OfferedTool], functions: dict[str, ScriptFunction]) -> list[_Group]:
    found: dict[str, list[OfferedTool]] = {}
    for tool in sorted(tools, key=lambda tool: tool.info.definition.name):
        found.setdefault(tool.source.name, []).append(tool)
    groups: list[_Group] = []
    for name in sorted(found):
        group = _Group(found[name][0].source, found[name])
        group.name_functions(functions)
        groups.append(group)
    return groups


def _deferred(names: Sequence[str], available: int) -> str:
    unit = "function" if len(names) == 1 else "functions"
    text = f"{len(names)} {unit}, shown when you search for tools"
    listed = f"{text}: {', '.join(names)}"
    return listed if len(listed) <= available else text


def _size(texts: Iterable[str]) -> int:
    lengths = [len(text) + 1 for text in texts]
    return sum(lengths)
