from functools import partial
from itertools import islice
from pathlib import Path, PurePath
from stat import S_ISDIR
from tempfile import NamedTemporaryFile

from harnessed.backends.filesystem import FileStat, SearchResult
from harnessed.errors import ConfigError
from harnessed.kernel import run_sync
from harnessed.models import FilesystemExecution
from harnessed.tools import ToolError

from .search import search_files


class LocalFilesystem:
    def __init__(self, root: str | Path) -> None:
        path = Path(root)
        self.root = path.resolve()

    def filesystem_execution(self) -> FilesystemExecution:
        return FilesystemExecution(environment="local", workspace_root=str(self.root))

    async def read(self, path: str | PurePath, *, offset: int = 0, limit: int | None = None) -> str:
        if offset < 0 or (limit is not None and limit < 0):
            raise ConfigError("File ranges must be non-negative")

        def read() -> str:
            with self._path(path).open(encoding="utf-8", newline="") as stream:
                remaining = offset
                while remaining:
                    chunk = stream.read(min(remaining, 65_536))
                    if not chunk:
                        return ""
                    remaining -= len(chunk)
                return stream.read() if limit is None else stream.read(limit)

        return await run_sync(read)

    async def read_bytes(self, path: str | PurePath, *, limit: int | None = None) -> bytes:
        if limit is not None and limit < 0:
            raise ConfigError("File ranges must be non-negative")

        def read() -> bytes:
            with self._path(path).open("rb") as stream:
                return stream.read() if limit is None else stream.read(limit)

        return await run_sync(read)

    async def write(self, path: str | PurePath, text: str) -> None:
        await run_sync(partial(self._write, path, text))

    async def stat(self, path: str | PurePath) -> FileStat:
        return await run_sync(lambda: self._stat(self._path(path)))

    def _write(self, path: str | PurePath, text: str) -> None:
        resolved = self._path(path)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="", dir=resolved.parent, delete=False
            ) as stream:
                temporary = Path(stream.name)
                stream.write(text)
            if resolved.exists():
                temporary.chmod(resolved.stat().st_mode)
            temporary.replace(resolved)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _path(self, path: str | PurePath, *, follow_symlinks: bool = True) -> Path:
        entry = self.root / path
        if follow_symlinks or entry.name == "..":
            resolved = entry.resolve()
        else:
            resolved = entry.parent.resolve() / entry.name
        if not resolved.is_relative_to(self.root):
            raise ConfigError(f"Path is outside the workspace: {path}")
        return resolved

    def _stat(self, path: Path) -> FileStat:
        info = path.lstat()
        return FileStat(
            path.relative_to(self.root).as_posix(),
            info.st_size,
            S_ISDIR(info.st_mode),
            info.st_mtime,
        )

    async def list(self, path: str | PurePath = Path()) -> tuple[FileStat, ...]:
        def entries() -> tuple[FileStat, ...]:
            return tuple(self._stat(item) for item in sorted(self._path(path).iterdir()))

        return await run_sync(entries)

    async def glob(self, pattern: str, *, limit: int = 1000) -> tuple[PurePath, ...]:
        if Path(pattern).is_absolute() or ".." in Path(pattern).parts:
            raise ConfigError("Glob patterns must stay inside the workspace")
        if limit < 1:
            raise ConfigError("Glob limit must be positive")

        def matches() -> tuple[PurePath, ...]:
            items = islice(self.root.glob(pattern), limit)
            return tuple(
                self._path(item, follow_symlinks=False).relative_to(self.root)
                for item in sorted(items)
            )

        return await run_sync(matches)

    async def grep(self, query: str, *, pattern: str = "**/*", limit: int = 100) -> SearchResult:
        return await search_files(self, query, pattern=pattern, limit=limit)

    async def exists(self, path: str | PurePath) -> bool:
        return await run_sync(lambda: self._path(path).exists())

    async def delete(self, path: str | PurePath) -> None:
        await run_sync(lambda: self._path(path, follow_symlinks=False).unlink())

    async def replace(self, path: str | PurePath, old: str, new: str) -> None:
        if not old:
            raise ToolError("The text to replace must not be empty.")

        def edit() -> None:
            with self._path(path).open(encoding="utf-8", newline="") as stream:
                text = stream.read()
            first = text.find(old)
            if first < 0 or text.find(old, first + 1) >= 0:
                found = "0" if first < 0 else "2 or more"
                raise ToolError(
                    f"Expected one match; found {found}. Read a more specific range first."
                )
            self._write(path, text.replace(old, new, 1))

        await run_sync(edit)
