import io
import tarfile
from pathlib import Path

import pytest

from harnessed.backends.docker import DockerCommands, DockerSandboxRef
from harnessed.errors import SandboxError
from harnessed.plugins import DockerSandbox
from harnessed.sandbox import SandboxLimits, Workspace, WorkspaceSnapshot
from harnessed.sandbox.workspace import seed_archive


def archive_of(*names: str, kind: bytes = tarfile.REGTYPE) -> bytes:
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name in names:
            info = tarfile.TarInfo(name)
            info.type = kind
            archive.addfile(info)
    return stream.getvalue()


@pytest.mark.parametrize(
    "name",
    ["/etc/passwd", "dir/../file", ".", "a//b", r"a\b", "C:/file", "./file"],
)
def test_snapshot_requires_portable_canonical_paths(name):
    with pytest.raises(ValueError):
        WorkspaceSnapshot.from_bytes(archive_of(name))


@pytest.mark.parametrize(
    "kind",
    [
        tarfile.LNKTYPE,
        tarfile.SYMTYPE,
        tarfile.CHRTYPE,
        tarfile.FIFOTYPE,
        tarfile.GNUTYPE_SPARSE,
        tarfile.XHDTYPE,
    ],
)
def test_snapshot_rejects_non_file_entries(kind):
    with pytest.raises(ValueError):
        WorkspaceSnapshot(archive_of("name", kind=kind))


@pytest.mark.parametrize(
    "names",
    [("a", "a"), ("a", "a/b"), ("a/b", "a")],
    ids=["duplicate", "file-first", "directory-first"],
)
def test_snapshot_rejects_ambiguous_names(names):
    with pytest.raises(ValueError):
        WorkspaceSnapshot.from_bytes(archive_of(*names))


def test_snapshot_rejects_incomplete_and_concatenated_archives():
    data = archive_of("data")
    with pytest.raises(ValueError):
        WorkspaceSnapshot.from_bytes(data[:512])
    with pytest.raises(ValueError):
        WorkspaceSnapshot.from_bytes(data + data)


def test_snapshot_bounds_files_and_implicit_parents():
    names = [f"dir-{i}/file" for i in range(5001)]
    data = archive_of(*names)
    with pytest.raises(ValueError, match="10000 entries"):
        WorkspaceSnapshot.from_bytes(data)


def test_snapshot_roundtrips_seed_and_never_opens_paths_on_host(tmp_path):
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "data.bin").write_bytes(b"\xff\x01")
    data = seed_archive(Workspace.copy_from(tmp_path), 65_536)
    snapshot = WorkspaceSnapshot.from_bytes(data)
    assert snapshot.data == data
    assert b"data.bin" not in repr(snapshot).encode()


@pytest.mark.parametrize("ref", ["c1", "--help", "", "a" * 64, "a" * 64 + ".invalid"])
def test_reference_rejects_arbitrary_docker_arguments(ref):
    with pytest.raises(ValueError, match="reference"):
        DockerSandboxRef(ref)


@pytest.mark.parametrize(
    ("workspace", "limits", "expected"),
    [
        (Workspace.empty(), SandboxLimits(max_transfer_bytes=512), "byte limit"),
        (Workspace.empty(), SandboxLimits(workspace_mb=1), "byte limit"),
        (Workspace.mount(Path()), SandboxLimits(), "mounted"),
    ],
)
async def test_restore_checks_limits_and_mount_before_launch(workspace, limits, expected):
    docker = DockerSandbox(
        image="unused",
        commands=DockerCommands(executable="missing"),
        workspace=workspace,
        limits=limits,
    )
    data = archive_of("regular") + bytes(1_048_576)
    snapshot = WorkspaceSnapshot.from_bytes(data)
    with pytest.raises(SandboxError, match=expected):
        await docker.restore(snapshot)
