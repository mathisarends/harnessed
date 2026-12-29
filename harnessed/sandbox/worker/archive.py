import base64
import io
import os
import stat
import sys
import tarfile
from collections.abc import Iterator
from pathlib import PurePosixPath

from . import filesystem
from .models import Request

MAX_ENTRIES = 10_000


def import_archive(request: Request) -> None:
    if sys.platform == "win32":
        raise RuntimeError("The sandbox worker must execute inside a POSIX sandbox")
    data = base64.b64decode(request.text, validate=True)
    if len(data) > request.max_transfer_bytes:
        raise ValueError("Workspace import exceeds max_transfer_bytes")
    members = list(entries(data))
    directories = []
    for member in members:
        if member.isdir():
            with filesystem.parent(member.name + "/.seed", create=True):
                directories.append(member)
        else:
            start = member.offset_data
            contents = data[start : start + member.size]
            filesystem.write_bytes(member.name, contents, request.max_transfer_bytes)
            with filesystem.opened(member.name) as fd:
                os.fchmod(fd, member.mode & 0o777)
    directories.sort(key=lambda item: item.name.count("/"), reverse=True)
    for member in directories:
        with filesystem.opened(member.name, directory=True) as fd:
            os.fchmod(fd, member.mode & 0o777)


def entries(data: bytes) -> Iterator[tarfile.TarInfo]:
    offset = 0
    block = tarfile.BLOCKSIZE
    seen: set[str] = set()
    directories: set[str] = set()
    files: set[str] = set()
    while offset + block <= len(data):
        header = data[offset : offset + block]
        if not any(header):
            if (
                len(data) < offset + 2 * block
                or len(data) % block
                or any(memoryview(data)[offset:])
            ):
                raise ValueError("Invalid end of workspace archive")
            return
        try:
            member = tarfile.TarInfo.frombuf(header, "utf-8", "strict")
        except (tarfile.HeaderError, UnicodeError) as error:
            raise ValueError("Invalid workspace archive header") from error
        _validate(member, seen, directories=directories, files=files)
        member.offset_data = offset + block
        offset = member.offset_data + ((member.size + block - 1) // block) * block
        if offset > len(data):
            break
        yield member
    raise ValueError("Truncated workspace archive")


def snapshot(request: Request) -> str:
    data = _capture(request.max_transfer_bytes)
    return base64.b64encode(data).decode("ascii")


def _capture(maximum: int) -> bytes:
    if sys.platform == "win32":
        raise RuntimeError("The sandbox worker must execute inside a POSIX sandbox")
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        pending = ["."]
        count = 0
        while pending:
            directory = pending.pop()
            with filesystem.opened(directory, directory=True) as fd, os.scandir(fd) as children:
                for child in children:
                    count += 1
                    if count > MAX_ENTRIES:
                        raise ValueError("Workspace snapshot exceeds 10000 entries")
                    relative = PurePosixPath(directory, child.name)
                    path = relative.as_posix()
                    info = child.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(path)
                    _append(archive, path, info, maximum=maximum)
    if output.tell() > maximum:
        raise ValueError("Workspace snapshot exceeds byte limit")
    return output.getvalue()


def _validate(
    member: tarfile.TarInfo, seen: set[str], *, directories: set[str], files: set[str]
) -> None:
    name = member.name
    parts = filesystem.parts(name)
    if not parts or "/".join(parts) != name or name in seen:
        raise ValueError("Invalid or duplicate workspace archive path")
    if member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE) or member.linkname:
        raise ValueError("Workspace archives may contain only regular files and directories")
    if member.size < 0 or (member.isdir() and member.size):
        raise ValueError("Invalid workspace entry size")
    seen.add(name)
    for parent in PurePosixPath(name).parents:
        if parent == PurePosixPath("."):
            break
        if parent.as_posix() in files:
            raise ValueError("Workspace file used as directory")
        directories.add(parent.as_posix())
    if member.isdir():
        directories.add(name)
    elif name in directories:
        raise ValueError("Workspace directory used as file")
    else:
        files.add(name)
    if len(files) + len(directories) > MAX_ENTRIES:
        raise ValueError("Workspace archive exceeds 10000 entries")


def _append(archive: tarfile.TarFile, path: str, info: os.stat_result, *, maximum: int) -> None:
    filesystem.parts(path)
    entry = tarfile.TarInfo(path)
    entry.mode = stat.S_IMODE(info.st_mode) & 0o777
    if archive.offset + tarfile.BLOCKSIZE > maximum:
        raise ValueError("Workspace snapshot exceeds byte limit")
    if stat.S_ISDIR(info.st_mode):
        entry.type = tarfile.DIRTYPE
        archive.addfile(entry)
        return
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Workspace snapshots reject links and special files")
    with filesystem.opened(path) as fd, os.fdopen(os.dup(fd), "rb") as stream:
        current = os.fstat(fd)
        if current.st_nlink != 1 or not os.path.samestat(info, current):
            raise ValueError("Workspace file changed during snapshot")
        entry.size = current.st_size
        if archive.offset + tarfile.BLOCKSIZE + entry.size > maximum:
            raise ValueError("Workspace snapshot exceeds byte limit")
        archive.addfile(entry, stream)
