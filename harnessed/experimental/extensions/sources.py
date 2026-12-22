import ast
import hashlib
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePath
from traceback import FrameSummary, extract_tb

SHARED_MODULES = sys.stdlib_module_names | {"harnessed"}


@dataclass(frozen=True, slots=True)
class ModuleSource:
    path: PurePath
    data: bytes
    package: bool = False


class ExtensionSources:
    def __init__(self, name: str, directory: Path, *, shown: PurePath) -> None:
        self.name = name
        self._directory = directory
        self._shown = shown
        file = PurePath(f"{name}.py")
        entry = ModuleSource(file, (directory / file).read_bytes())
        self.modules = {name: entry}
        self._missing: set[str] = set()
        pending = [name]
        while pending:
            importer = pending.pop()
            for imported in self._imports(importer):
                self._collect(imported, pending)
        self.version = self._version(entry)

    def frames(self, error: BaseException) -> list[FrameSummary]:
        entry = self.modules[self.name]
        filename = self.filename(entry)
        lines = entry.data.decode("utf-8", errors="replace").splitlines()
        return [
            FrameSummary(filename, frame.lineno, frame.name, line=lines[frame.lineno - 1])
            for frame in extract_tb(error.__traceback__)
            if frame.filename == filename and frame.lineno
        ]

    def filename(self, source: ModuleSource) -> str:
        return (self._shown / source.path).as_posix()

    def _collect(self, name: str, pending: list[str]) -> None:
        parts = name.split(".")
        for length in range(1, len(parts) + 1):
            qualified = ".".join(parts[:length])
            if qualified in self._missing:
                return
            source = self.modules.get(qualified)
            if source is None:
                source = self._read(PurePath(*parts[:length]))
                if source is None:
                    self._missing.add(qualified)
                    return
                self.modules[qualified] = source
                pending.append(qualified)
            if not source.package:
                return

    def _read(self, candidate: PurePath) -> ModuleSource | None:
        init = candidate / "__init__.py"
        if (self._directory / init).is_file():
            return ModuleSource(init, (self._directory / init).read_bytes(), package=True)
        module = candidate.with_suffix(".py")
        if (self._directory / module).is_file():
            return ModuleSource(module, (self._directory / module).read_bytes())
        if (self._directory / candidate).is_dir():
            return ModuleSource(candidate, b"", package=True)
        return None

    def _imports(self, name: str) -> Iterator[str]:
        source = self.modules[name]
        tree = ast.parse(source.data, filename=self.filename(source))
        package = name.split(".")
        if not source.package:
            package.pop()
        for node in ast.walk(tree):
            match node:
                case ast.Import():
                    for alias in node.names:
                        if alias.name.partition(".")[0] not in SHARED_MODULES:
                            yield alias.name
                case ast.ImportFrom():
                    yield from _from_imports(package, node)

    def _version(self, entry: ModuleSource) -> str:
        digest = hashlib.sha256(entry.data)
        for name, source in sorted(self.modules.items()):
            if source is not entry:
                digest.update(b"\0" + name.encode() + b"\0")
                digest.update(b"P" if source.package else b"M")
                digest.update(hashlib.sha256(source.data).digest())
        return digest.hexdigest()[:12]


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
