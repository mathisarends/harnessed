from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated

from pydantic import Field

from harnessed.filesystem import FileStat, FilesystemBackend, SearchResult
from harnessed.kernel import needs
from harnessed.models import FilesystemExecution, FilesystemExecutionProvider
from harnessed.plugin import Plugin, PluginConfig
from harnessed.prompts import Instructions
from harnessed.tools import tool


class FilesystemAction(StrEnum):
    READ = "read"
    WRITE = "write"
    LIST = "list"
    SEARCH = "search"
    EDIT = "edit"
    DELETE = "delete"


@dataclass(frozen=True, slots=True)
class PathMatches:
    paths: tuple[str, ...]
    truncated: bool


_INSTRUCTIONS = Instructions(
    text=(
        "File paths are relative to the workspace. Read a range before editing. "
        "Use glob and grep to discover relevant files."
    )
)


class Filesystem(Plugin[PluginConfig], slot="filesystem"):
    files = needs(FilesystemBackend)

    def review_execution(
        self,
        action: StrEnum | None,
        arguments: Mapping[str, object],  # noqa: ARG002 -- part of the contract; the target is fixed
    ) -> FilesystemExecution | None:
        if isinstance(action, FilesystemAction) and isinstance(
            self.files, FilesystemExecutionProvider
        ):
            return self.files.filesystem_execution()
        return None

    def instructions(self) -> Instructions:
        return _INSTRUCTIONS

    @tool(
        deferred=False,
        action=FilesystemAction.READ,
        readonly=True,
        parallel=True,
        description="Read a UTF-8 character range; use offset/limit for large files.",
    )
    async def read_file(
        self,
        path: str,
        offset: Annotated[int, Field(ge=0, description="Unicode characters to skip")] = 0,
        limit: Annotated[
            int, Field(ge=1, le=16_000, description="Maximum Unicode characters to read")
        ] = 8000,
    ) -> str:
        text = await self.files.read(Path(path), offset=offset, limit=limit + 1)
        content = text[:limit]
        if len(text) > limit:
            content += (
                f"\n\n[File read truncated. Continue with offset={offset + limit}, limit={limit}.]"
            )
        return content

    @tool(
        deferred=False,
        action=FilesystemAction.WRITE,
        description="Atomically replace a UTF-8 file, creating parent directories if needed.",
    )
    async def write_file(self, path: str, text: str) -> str:
        await self.files.write(Path(path), text)
        return f"Wrote {path}"

    @tool(
        deferred=False,
        action=FilesystemAction.LIST,
        readonly=True,
        parallel=True,
        description="List direct children with file sizes and kinds.",
    )
    async def list_dir(self, path: str = ".") -> Sequence[FileStat]:
        return await self.files.list(Path(path))

    @tool(
        deferred=False,
        action=FilesystemAction.SEARCH,
        readonly=True,
        parallel=True,
        description="Find workspace paths using a glob pattern; results are bounded by limit.",
    )
    async def glob(
        self,
        pattern: str,
        limit: Annotated[int, Field(ge=1, le=1000)] = 200,
    ) -> PathMatches:
        paths = await self.files.glob(pattern, limit=limit + 1)
        return PathMatches(tuple(path.as_posix() for path in paths[:limit]), len(paths) > limit)

    @tool(
        deferred=False,
        action=FilesystemAction.SEARCH,
        readonly=True,
        parallel=True,
        description=(
            "Find literal text in bounded UTF-8 previews; narrow patterns for large trees."
        ),
    )
    async def grep(
        self,
        query: Annotated[str, Field(min_length=1)],
        pattern: str = "**/*",
        limit: Annotated[int, Field(ge=1, le=500)] = 100,
    ) -> SearchResult:
        return await self.files.grep(query, pattern=pattern, limit=limit)

    @tool(
        deferred=False,
        action=FilesystemAction.EDIT,
        description="Replace exactly one matching text fragment; ambiguous edits fail.",
    )
    async def edit(
        self,
        path: str,
        old: Annotated[str, Field(min_length=1)],
        new: str,
    ) -> str:
        await self.files.replace(Path(path), old, new)
        return f"Edited {path}"

    @tool(deferred=False, action=FilesystemAction.DELETE, description="Delete one workspace file.")
    async def delete_file(self, path: str) -> str:
        await self.files.delete(Path(path))
        return f"Deleted {path}"
