import ast
import hashlib
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

SHARED_MODULES = sys.stdlib_module_names | {"harnessed"}


@dataclass(frozen=True, slots=True)
class ModuleSource:
    path: Path
    data: bytes
    directories: tuple[Path, ...] = ()


class ExtensionSources:
    """Capture local Python imports once so a tool's lazy imports use the loaded revision."""

    def __init__(self, path: Path, roots: tuple[Path, ...]) -> None:
        entry = ModuleSource(path, path.read_bytes())
        self.modules = {path.stem: entry}
        self._roots = (path.parent, *roots)
        self._missing: set[str] = set()
        pending = [path.stem]
        while pending:
            name = pending.pop()
            source = self.modules[name]
            for imported in _imports(name, source):
                self._collect(imported, pending)
        self.version = self._version(entry)

    def _collect(self, name: str, pending: list[str]) -> None:
        parts = name.split(".")
        directories = self._roots
        for index, part in enumerate(parts, 1):
            qualified = ".".join(parts[:index])
            if qualified in self._missing or not directories:
                return
            source = self.modules.get(qualified)
            if source is None:
                source = _resolve(part, directories)
                if source is None:
                    self._missing.add(qualified)
                    return
                self.modules[qualified] = source
                pending.append(qualified)
            directories = source.directories

    def _version(self, entry: ModuleSource) -> str:
        digest = hashlib.sha256(entry.data)
        for name, source in sorted(self.modules.items()):
            if source is not entry:
                digest.update(b"\0" + name.encode() + b"\0")
                digest.update(b"P" if source.directories else b"M")
                digest.update(hashlib.sha256(source.data).digest())
        return digest.hexdigest()[:12]


def _resolve(part: str, directories: tuple[Path, ...]) -> ModuleSource | None:
    namespaces: list[Path] = []
    for directory in directories:
        candidate = directory / part
        init = candidate / "__init__.py"
        if init.is_file():
            return ModuleSource(init, init.read_bytes(), (candidate,))
        module = candidate.with_suffix(".py")
        if module.is_file():
            return ModuleSource(module, module.read_bytes())
        if candidate.is_dir():
            namespaces.append(candidate)
    if namespaces:
        return ModuleSource(namespaces[0], b"", tuple(namespaces))
    return None


def _imports(name: str, source: ModuleSource) -> Iterator[str]:
    tree = ast.parse(source.data, filename=str(source.path))
    package = name.split(".")
    if not source.directories:
        package.pop()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.partition(".")[0] not in SHARED_MODULES:
                    yield alias.name
        elif isinstance(node, ast.ImportFrom):
            yield from _from_imports(package, node)


def _from_imports(package: list[str], node: ast.ImportFrom) -> Iterator[str]:
    if node.level > len(package) + 1:
        return
    prefix = package[: len(package) + 1 - node.level] if node.level else []
    if node.module:
        if not node.level and node.module.partition(".")[0] in SHARED_MODULES:
            return
        prefix = [*prefix, node.module]
    if prefix:
        yield ".".join(prefix)
    for alias in node.names:
        if alias.name != "*":
            yield ".".join((*prefix, alias.name))
