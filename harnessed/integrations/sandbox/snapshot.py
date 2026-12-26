import json
import os
import stat
import sys
from collections.abc import Iterable, Iterator
from contextlib import closing
from pathlib import Path
from typing import IO

from pydantic import TypeAdapter

from harnessed.errors import ConfigError, SandboxError, WorkspaceConflict
from harnessed.workspace import Blob, Directory, Json, JsonLines, LocalDirectory, Text

from .types import BYTES_PER_MIB, SandboxLimits, Workspace
from .workspace import MAX_ENTRIES, local_entries

_JSON_ADAPTER = TypeAdapter(object)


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
        if isinstance(source, Blob):
            data = source.content if isinstance(source.content, bytes) else source.content()
            if isinstance(data, bytes):
                self._append(data, target)
            else:
                with closing(data):
                    self._stream(data, target)
            return
        for chunk in _encode(source):
            self._append(chunk, target)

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


def _encode(source: Text | Json | JsonLines) -> Iterator[bytes]:
    match source:
        case Text(content):
            text = content if isinstance(content, str) else content()
            yield text.encode("utf-8")
        case Json(value):
            yield _json(value() if callable(value) else value)
        case JsonLines(rows):
            for row in rows if isinstance(rows, Iterable) else rows():
                yield _json(row) + b"\n"


def _json(value: object) -> bytes:
    data = _JSON_ADAPTER.dump_python(value, mode="json", warnings="error")
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
