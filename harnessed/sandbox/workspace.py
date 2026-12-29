import fnmatch
import io
import os
import stat
import tarfile
from collections.abc import Iterator
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile

from harnessed.backends import Filesystem
from harnessed.errors import ConfigError, SandboxError
from harnessed.kernel import run_sync

from .config import SandboxLimits, Workspace, workspace_path

MAX_ENTRIES = 10_000


@dataclass(frozen=True, slots=True)
class LocalEntry:
    path: Path
    relative: str
    info: os.stat_result


def seed_archive(workspace: Workspace, maximum: int) -> bytes:
    output = io.BytesIO()
    total = 0
    with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for count, item in enumerate(local_entries(workspace), 1):
            if count > MAX_ENTRIES:
                raise SandboxError("Workspace copy exceeds 10000 entries")
            entry = tarfile.TarInfo(item.relative)
            entry.mode = stat.S_IMODE(item.info.st_mode) & 0o777
            if stat.S_ISDIR(item.info.st_mode):
                entry.type = tarfile.DIRTYPE
                archive.addfile(entry)
            else:
                total += item.info.st_size
                if total > maximum:
                    raise SandboxError("Workspace copy exceeds max_transfer_bytes")
                entry.size = item.info.st_size
                with item.path.open("rb") as stream:
                    archive.addfile(entry, stream)
            if output.tell() > maximum:
                raise SandboxError("Workspace archive exceeds max_transfer_bytes")
    value = output.getvalue()
    if len(value) > maximum:
        raise SandboxError("Workspace archive exceeds max_transfer_bytes")
    return value


def local_entries(workspace: Workspace) -> Iterator[LocalEntry]:
    root = source_root(workspace)
    for directory, directories, files in os.walk(root, followlinks=False):
        current = Path(directory)
        kept: list[str] = []
        for name in sorted([*directories, *files]):
            path = current / name
            relative = path.relative_to(root).as_posix()
            if any(
                fnmatch.fnmatchcase(name, pattern) or fnmatch.fnmatchcase(relative, pattern)
                for pattern in workspace.exclude
            ):
                continue
            info = path.lstat()
            if path.is_symlink() or path.is_junction():
                raise SandboxError(f"Workspace links are not supported: {relative}")
            if stat.S_ISDIR(info.st_mode):
                kept.append(name)
            elif not stat.S_ISREG(info.st_mode):
                raise SandboxError(f"Workspace special files are not supported: {relative}")
            yield LocalEntry(path, relative, info)
        directories[:] = kept


def source_root(workspace: Workspace) -> Path:
    root = workspace.path.resolve(strict=True)
    if not root.is_dir():
        raise ConfigError("Workspace source must be a directory")
    return root


async def export_workspace(
    files: Filesystem, limits: SandboxLimits, *, source: str, destination: str | Path
) -> None:
    workspace_path(Path(source).as_posix())
    data = await files.read_bytes(Path(source), limit=limits.max_transfer_bytes + 1)
    if len(data) > limits.max_transfer_bytes:
        raise SandboxError("Export exceeds max_transfer_bytes")
    await run_sync(partial(_export_file, Path(destination), data))


def _export_file(destination: Path, data: bytes) -> None:
    destination = destination.absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
