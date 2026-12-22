import ast
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path, PurePath, PurePosixPath
from tempfile import TemporaryDirectory

from harnessed.filesystem import FileStat, FilesystemBackend, LocalFilesystem
from harnessed.kernel import run_sync

from .sources import ExtensionSources, ModuleSource

NAME_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
_WORKSPACE_DIRECTORY = PurePosixPath(".harnessed/extensions")
_MAX_DESCRIPTION_CHARS = 200


class ExtensionFiles:
    def __init__(self, directory: Path, workspace: FilesystemBackend | None) -> None:
        shared = workspace is None or isinstance(workspace, LocalFilesystem)
        self.shown = directory.absolute() if shared else _WORKSPACE_DIRECTORY
        self._directory = directory
        self._library = LocalFilesystem(directory)
        self._workspace = None if shared else workspace

    async def edited(self, name: str) -> ExtensionSources:
        async with self._checkout() as directory:
            return await run_sync(partial(ExtensionSources, name, directory, shown=self.shown))

    async def stored(self, name: str) -> ExtensionSources:
        return await run_sync(partial(ExtensionSources, name, self._directory, shown=self.shown))

    async def descriptions(self) -> dict[str, str | None]:
        async with self._checkout() as directory:
            return await run_sync(partial(_descriptions, directory))

    async def store(self, sources: ExtensionSources) -> None:
        if self._workspace is None:
            return
        for source in sources.modules.values():
            if source.path.suffix == ".py" and not await self._is_stored(source):
                await self._library.write(source.path, source.data.decode("utf-8"))

    async def publish(self) -> None:
        if self._workspace is None:
            return
        present = await _python_files(self._workspace, self.shown)
        for path in await _python_files(self._library, PurePath()):
            if self.shown / path not in present:
                text = await self._library.read(path)
                await self._workspace.write(self.shown / path, text)

    async def _is_stored(self, source: ModuleSource) -> bool:
        if not await self._library.exists(source.path):
            return False
        return await self._library.read_bytes(source.path) == source.data

    @asynccontextmanager
    async def _checkout(self) -> AsyncGenerator[Path, None]:
        if self._workspace is None:
            yield self._directory
            return
        with TemporaryDirectory(prefix="harnessed-extensions-") as temporary:
            copy = Path(temporary)
            for path in await _python_files(self._workspace, self.shown):
                data = await self._workspace.read_bytes(path)
                await run_sync(partial(_write, copy / path.relative_to(self.shown), data))
            yield copy


async def _python_files(files: FilesystemBackend, directory: PurePath) -> list[PurePath]:
    found: list[PurePath] = []
    pending = [directory]
    while pending:
        current = pending.pop()
        try:
            entries = await files.list(current)
        except FileNotFoundError:
            continue
        for entry in entries:
            path = current / PurePosixPath(entry.path).name
            if _importable(entry, path):
                target = pending if entry.is_dir else found
                target.append(path)
    return found


def _importable(entry: FileStat, path: PurePath) -> bool:
    if entry.is_dir:
        return path.name.isidentifier() and path.name != "__pycache__"
    return path.suffix == ".py" and path.stem.isidentifier()


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _descriptions(directory: Path) -> dict[str, str | None]:
    return {
        path.stem: _description(path)
        for path in directory.glob("*.py")
        if re.fullmatch(NAME_PATTERN, path.stem)
    }


def _description(path: Path) -> str | None:
    try:
        docstring = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8")))
    except (OSError, SyntaxError, ValueError):
        return None
    if docstring is None:
        return None
    first = docstring.strip().partition("\n")[0]
    if first == "":
        return None
    return first[:_MAX_DESCRIPTION_CHARS]
