from functools import partial
from itertools import islice
from pathlib import Path, PurePath
from tempfile import NamedTemporaryFile

from harnessed.kernel import run_sync
from harnessed.models import FilesystemExecution
from harnessed.tools import ToolError

from .contracts import FileStat, SearchResult
from .search import search_files


class LocalFilesystem:
    """Threaded UTF-8 filesystem with workspace containment and atomic writes."""

    def __init__(self, root: str | Path) -> None:
        path = Path(root)
        self.root = path.resolve()

    def filesystem_execution(self) -> FilesystemExecution:
        return FilesystemExecution(environment="local", workspace_root=str(self.root))

    async def read(self, path: PurePath, *, offset: int = 0, limit: int | None = None) -> str:
        if offset < 0 or (limit is not None and limit < 0):
            raise ValueError("File ranges must be non-negative")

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

    async def read_bytes(self, path: PurePath, *, limit: int | None = None) -> bytes:
        """Read at most limit bytes, or the complete file when no limit is set."""
        if limit is not None and limit < 0:
            raise ValueError("File ranges must be non-negative")

        def read() -> bytes:
            with self._path(path).open("rb") as stream:
                return stream.read() if limit is None else stream.read(limit)

        return await run_sync(read)

    async def write(self, path: PurePath, text: str) -> None:
        await run_sync(partial(self._write, path, text))

    async def stat(self, path: PurePath) -> FileStat:
        return await run_sync(lambda: self._stat(self._path(path)))

    def _path(self, path: PurePath) -> Path:
        resolved = (self.root / path).resolve()
        if not resolved.is_relative_to(self.root):
            raise ValueError(f"Path is outside the workspace: {path}")
        return resolved

    def _write(self, path: PurePath, text: str) -> None:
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

    def _stat(self, path: Path) -> FileStat:
        info = path.stat()
        return FileStat(
            path.relative_to(self.root).as_posix(), info.st_size, path.is_dir(), info.st_mtime
        )

    async def list(self, path: PurePath = Path()) -> tuple[FileStat, ...]:
        def entries() -> tuple[FileStat, ...]:
            return tuple(
                self._stat(self._path(item)) for item in sorted(self._path(path).iterdir())
            )

        return await run_sync(entries)

    async def glob(self, pattern: str, *, limit: int = 1000) -> tuple[PurePath, ...]:
        if Path(pattern).is_absolute() or ".." in Path(pattern).parts:
            raise ValueError("Glob patterns must stay inside the workspace")
        if limit < 1:
            raise ValueError("Glob limit must be positive")

        def matches() -> tuple[PurePath, ...]:
            items = islice(self.root.glob(pattern), limit)
            return tuple(self._path(item).relative_to(self.root) for item in sorted(items))

        return await run_sync(matches)

    async def grep(self, query: str, *, pattern: str = "**/*", limit: int = 100) -> SearchResult:
        return await search_files(self, query, pattern=pattern, limit=limit)

    async def exists(self, path: PurePath) -> bool:
        return await run_sync(lambda: self._path(path).exists())

    async def delete(self, path: PurePath) -> None:
        await run_sync(lambda: self._path(path).unlink())

    async def replace(self, path: PurePath, old: str, new: str) -> None:
        if not old:
            raise ToolError("The text to replace must not be empty.")

        def edit() -> None:
            with self._path(path).open(encoding="utf-8", newline="") as stream:
                text = stream.read()
            count = text.count(old)
            if count != 1:
                raise ToolError(
                    f"Expected one match; found {count}. Read a more specific range first."
                )
            self._write(path, text.replace(old, new, 1))

        await run_sync(edit)
