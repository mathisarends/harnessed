import builtins
import json
import keyword
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from harnessed.models import JSONMapping, JSONValue, to_dict

type _Schema = Mapping[str, JSONValue]

SIGNATURE_FUNCTION = "signature"
_RESERVED_NAMES = frozenset({*dir(builtins), *keyword.kwlist, "asyncio", SIGNATURE_FUNCTION})
_MAX_LINE_CHARS = 100
_SCALARS = {
    "string": "str",
    "integer": "int",
    "number": "float",
    "boolean": "bool",
    "null": "None",
}


@dataclass(frozen=True, slots=True)
class Signature:
    __hash__ = None

    function: str
    types: Mapping[str, str]

    @property
    def text(self) -> str:
        return "\n".join((self.function, *self.types.values()))


def function_name(tool: str, taken: Iterable[str]) -> str:
    return _unique_name(tool, {*taken, *_RESERVED_NAMES})


def render_signature(
    name: str,
    parameters: JSONMapping,
    returns: JSONMapping,
    *,
    description: str,
    avoid: Iterable[str] = (),
) -> Signature:
    types = _TypeWriter(name, avoid)
    arguments = types.arguments(parameters)
    result = types.annotation(returns, _Site(returns, "Result"))
    head = f"async def {name}({arguments}) -> {result}"
    comments = [*description.strip().splitlines(), *_parameter_notes(parameters)]
    if not comments:
        return Signature(head, types.declarations)
    if len(comments) == 1 and len(head) + len(comments[0]) < _MAX_LINE_CHARS:
        return Signature(f"{head}  # {comments[0]}", types.declarations)
    lines = [head, *(f"    # {line}".rstrip() for line in comments)]
    return Signature("\n".join(lines), types.declarations)


@dataclass(frozen=True, slots=True)
class _Site:
    __hash__ = None

    root: _Schema
    title: str


class _TypeWriter:
    def __init__(self, function: str, avoid: Iterable[str]) -> None:
        self.declarations: dict[str, str] = {}
        self._function = function
        self._taken = {*avoid, *_RESERVED_NAMES}
        self._references: dict[str, str] = {}

    def arguments(self, parameters: _Schema) -> str:
        fields = _properties(parameters)
        if not fields:
            return ""
        required = _names(parameters.get("required"))
        rendered: list[str] = []
        for name, schema in fields.items():
            annotation = self.annotation(schema, _Site(parameters, name))
            text = f"{name if name.isidentifier() else json.dumps(name)}: {annotation}"
            if name not in required:
                text += f" = {_literal(schema['default']) if 'default' in schema else '...'}"
            rendered.append(text)
        return f"*, {', '.join(rendered)}"

    def annotation(self, schema: _Schema, site: _Site) -> str:
        reference = schema.get("$ref")
        if isinstance(reference, str):
            return self._referenced(reference, site)
        if "const" in schema:
            return f"Literal[{_literal(schema['const'])}]"
        choices = schema.get("enum")
        if isinstance(choices, list | tuple):
            return f"Literal[{', '.join(map(_literal, choices))}]"
        for key in ("anyOf", "oneOf", "allOf"):
            options = _schemas(schema.get(key))
            if options:
                separator = " & " if key == "allOf" else " | "
                members = [self.annotation(option, site) for option in options]
                return separator.join(dict.fromkeys(members))
        kinds = schema.get("type")
        if isinstance(kinds, list | tuple):
            members = [self._typed(kind, schema, site) for kind in kinds]
            return " | ".join(dict.fromkeys(members))
        return self._typed(kinds, schema, site)

    def _typed(self, kind: JSONValue, schema: _Schema, site: _Site) -> str:
        match kind:
            case "array":
                items = schema.get("items")
                if not isinstance(items, Mapping):
                    return "list[Any]"
                return f"list[{self.annotation(items, site)}]"
            case "object":
                return self._object(schema, site)
            case str() if kind in _SCALARS:
                return _SCALARS[kind]
            case _:
                return "Any"

    def _object(self, schema: _Schema, site: _Site) -> str:
        if _properties(schema):
            title = schema.get("title")
            name = self._reserve(title if isinstance(title, str) else site.title)
            self._declare(name, schema, site.root)
            return name
        values = schema.get("additionalProperties")
        if isinstance(values, Mapping) and values:
            return f"dict[str, {self.annotation(values, site)}]"
        return "dict[str, Any]"

    def _referenced(self, reference: str, site: _Site) -> str:
        if reference in self._references:
            return self._references[reference]
        target = _resolve(reference, site.root)
        if target is None:
            return "Any"
        title = reference.rpartition("/")[2]
        if not _properties(target):
            return self.annotation(target, _Site(site.root, title))
        label = target.get("title")
        name = self._reserve(label if isinstance(label, str) else title)
        self._references[reference] = name
        self._declare(name, target, site.root)
        return name

    def _reserve(self, title: str) -> str:
        words = re.findall(r"[^\W_]+", title)
        base = "".join(word[0].upper() + word[1:] for word in words)
        if title == "Result" or not base:
            owner = "".join(part[:1].upper() + part[1:] for part in self._function.split("_"))
            base = f"{owner}Result"
        name = _unique_name(base, self._taken)
        self._taken.add(name)
        return name

    def _declare(self, name: str, schema: _Schema, root: _Schema) -> None:
        self.declarations[name] = ""
        required = _names(schema.get("required"))
        fields: list[str] = []
        noted = False
        for key, value in _properties(schema).items():
            annotation = self.annotation(value, _Site(root, f"{name} {key}"))
            if key not in required:
                annotation = f"NotRequired[{annotation}]"
            field = f"{key if key.isidentifier() else json.dumps(key)}: {annotation}"
            note = _note(value)
            fields.append(f"{field}  # {note}" if note else field)
            noted = noted or bool(note)
        line = f"class {name}(TypedDict): {'; '.join(fields)}"
        if noted or len(line) > _MAX_LINE_CHARS:
            line = "\n    ".join((f"class {name}(TypedDict):", *fields))
        self.declarations[name] = line


def _parameter_notes(parameters: _Schema) -> list[str]:
    notes = {name: _note(schema) for name, schema in _properties(parameters).items()}
    return [f"{name}: {note}" for name, note in notes.items() if note]


def _note(schema: _Schema) -> str:
    description = schema.get("description")
    return " ".join(description.split()) if isinstance(description, str) else ""


def _properties(schema: _Schema) -> dict[str, _Schema]:
    properties = schema.get("properties")
    found: dict[str, _Schema] = {}
    if isinstance(properties, Mapping):
        for name, value in properties.items():
            found[name] = value if isinstance(value, Mapping) else {}
    return found


def _schemas(value: JSONValue) -> list[_Schema]:
    if not isinstance(value, list | tuple):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _names(value: JSONValue) -> frozenset[str]:
    if not isinstance(value, list | tuple):
        return frozenset()
    return frozenset(item for item in value if isinstance(item, str))


def _resolve(reference: str, root: _Schema) -> _Schema | None:
    if not reference.startswith("#"):
        return None
    node: JSONValue = root
    for part in reference.removeprefix("#").strip("/").split("/"):
        if part and isinstance(node, Mapping):
            node = node.get(part.replace("~1", "/").replace("~0", "~"))
    return node if isinstance(node, Mapping) else None


def _literal(value: JSONValue) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    return repr(to_dict(value))


def _unique_name(text: str, taken: Iterable[str]) -> str:
    base = re.sub(r"\W", "_", text)
    if not base or base[0].isdigit():
        base = f"_{base}"
    unavailable = set(taken)
    name = f"{base}_" if base in _RESERVED_NAMES else base
    number = 2
    while name in unavailable:
        name = f"{base}{number}"
        number += 1
    return name
