import os
import stat
import sys
from contextlib import closing
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import IO, Self

from harnessed.backends import Filesystem
from harnessed.errors import ConfigError, SandboxError, WorkspaceConflict
from harnessed.kernel import run_sync
from harnessed.workspace import Blob, Directory, Json, JsonLines, LocalDirectory, Text
from harnessed.workspace.encoding import json_bytes

from .client import WorkerClient
from .config import BYTES_PER_MIB, SandboxLimits, Workspace
from .worker.archive import entries
from .workspace import MAX_ENTRIES, local_entries


@dataclass(frozen=True, slots=True)
class WorkspaceSnapshot:
    data: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.data, bytes):
            raise ConfigError("Snapshot data must be bytes")
        self._validate()

    @classmethod
    def from_bytes(cls, data: bytes) -> Self:
        return cls(data)

    def _validate(self) -> None:
        for _ in entries(self.data):
            pass


async def capture_workspace(files: Filesystem) -> WorkspaceSnapshot:
    if not isinstance(files, WorkerClient):
        raise SandboxError("This sandbox does not support workspace snapshots")
    data = await files.snapshot_bytes()
    return await run_sync(partial(WorkspaceSnapshot.from_bytes, data))


def materialize(root: Directory, path: Path, limits: SandboxLimits) -> None:
    maximum = min(limits.max_transfer_bytes, limits.workspace_mb * BYTES_PER_MIB)
    write = _WriteSnapshot(path, maximum)
    try:
        write(root, path)
    except FileExistsError as error:
        raise WorkspaceConflict(
            f"Duplicate workspace name on this host: {error.filename}"
        ) from error


class _WriteSnapshot:
    def __init__(self, path: Path, maximum: int) -> None:
        self.root = path
        self.remaining = maximum
        self.entries = 0

    def __call__(self, directory: Directory, parent: Path) -> None:
        for mount in directory.mounts:
            path = parent / mount.name
            self._claim(path)
            match mount.source:
                case Directory() as subtree:
                    path.mkdir()
                    self(subtree, path)
                case LocalDirectory() as local:
                    path.mkdir()
                    self._copy(local, path)
                case source:
                    with path.open("xb") as target:
                        self._write(source, target)

    def _copy(self, local: LocalDirectory, parent: Path) -> None:
        source = Workspace.copy_from(local.path, exclude=local.exclude)
        if self.root.resolve().is_relative_to(source.path.resolve()):
            raise ConfigError("LocalDirectory cannot include the workspace staging directory")
        for item in local_entries(source):
            path = parent / item.relative
            self._claim(path)
            if stat.S_ISDIR(item.info.st_mode):
                path.mkdir()
                continue
            with item.path.open("rb") as stream, path.open("xb") as target:
                self._stream(stream, target)
            if os.name != "nt":
                path.chmod(item.info.st_mode & 0o777)

    def _claim(self, path: Path) -> None:
        self.entries += 1
        if self.entries > MAX_ENTRIES:
            raise SandboxError("Workspace copy exceeds 10000 entries")
        if os.name == "nt" and (path.name.endswith((" ", ".")) or _reserved(path)):
            raise ConfigError(f"Unsupported workspace name on Windows: {path.name!r}")

    def _write(self, source: Blob | Text | Json | JsonLines, target: IO[bytes]) -> None:
        match source:
            case Blob(content):
                data = content if isinstance(content, bytes) else content()
                if isinstance(data, bytes):
                    self._append(data, target)
                else:
                    with closing(data):
                        self._stream(data, target)
            case JsonLines():
                source.write(partial(self._append, target=target))
            case Text(content):
                text = content if isinstance(content, str) else content()
                self._append(text.encode("utf-8"), target)
            case Json(value):
                self._append(json_bytes(value() if callable(value) else value), target)

    def _stream(self, stream: IO[bytes], target: IO[bytes]) -> None:
        while chunk := stream.read(min(self.remaining + 1, 65_536)):
            self._append(chunk, target)

    def _append(self, data: bytes, target: IO[bytes]) -> None:
        self.remaining -= len(data)
        if self.remaining < 0:
            raise SandboxError("Workspace copy exceeds max_transfer_bytes or workspace_mb")
        target.write(data)


def _reserved(path: Path) -> bool:
    if sys.version_info < (3, 13):
        return path.is_reserved()
    if os.name == "nt":
        return os.path.isreserved(path.name)
    return False
