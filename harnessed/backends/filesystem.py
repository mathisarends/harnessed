from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePath
from typing import Protocol


@dataclass(frozen=True, slots=True)
class FileStat:
    path: str
    size: int
    is_dir: bool
    modified: float


@dataclass(frozen=True, slots=True)
class SearchResult:
    matches: tuple[str, ...]
    scanned_files: int
    notes: tuple[str, ...] = ()


class Filesystem(Protocol):
    """Workspace operations with character-based text ranges and byte-based binary limits.

    Invalid UTF-8 raises UnicodeError. A read returns the requested range up to
    EOF or raises ValueError if a backend's byte budget cannot hold that range;
    it must never silently shorten the requested character or byte limit.
    """

    async def read(self, path: str | PurePath, *, offset: int = 0, limit: int | None = None) -> str:
        """Read UTF-8 text using character offsets and limits; never truncate for a byte budget."""
        ...

    async def read_bytes(self, path: str | PurePath, *, limit: int | None = None) -> bytes:
        """Read up to limit bytes, or the complete file when limit is None."""
        ...

    async def write(self, path: str | PurePath, text: str) -> None:
        """Create or replace a UTF-8 text file in the workspace."""
        ...

    async def list(self, path: str | PurePath) -> Sequence[FileStat]:
        """List the immediate children of a workspace directory with their metadata."""
        ...

    async def glob(self, pattern: str, *, limit: int = 1000) -> Sequence[PurePath]:
        """Return matching workspace paths up to the requested result limit."""
        ...

    async def grep(self, query: str, *, pattern: str = "**/*", limit: int = 100) -> SearchResult:
        """Search at most 1000 paths and 200000 characters per UTF-8 file.

        Skip invalid UTF-8, report path/match/preview limits in notes, and raise
        ValueError if a byte budget cannot hold a preview or the search result.
        Backends can use search_files as a fallback without remote batching.
        """
        ...

    async def stat(self, path: str | PurePath) -> FileStat:
        """Return metadata for a workspace path, failing when it does not exist."""
        ...

    async def exists(self, path: str | PurePath) -> bool:
        """Report whether a workspace path exists."""
        ...

    async def delete(self, path: str | PurePath) -> None:
        """Delete the addressed workspace file."""
        ...

    async def replace(self, path: str | PurePath, old: str, new: str) -> None:
        """Replace one non-empty literal in a UTF-8 file only if its match is unique.

        Overlapping matches count as separate matches.
        """
        ...
