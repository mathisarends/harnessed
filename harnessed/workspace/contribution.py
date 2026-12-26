from dataclasses import dataclass
from pathlib import PurePath

from harnessed.errors import LifecycleError, WorkspaceConflict
from harnessed.kernel import Key, PluginScope

from .nodes import Directory, Mount


class WorkspaceSource:
    def __init__(self, directory: Directory) -> None:
        self._directory: Directory | None = directory

    @property
    def pending(self) -> bool:
        return self._directory is not None

    def take(self) -> Directory:
        directory = self._directory
        if directory is None:
            raise LifecycleError("Workspace inputs have already been used by this session")
        self._directory = None
        return directory


@dataclass(frozen=True, slots=True)
class WorkspaceInputs:
    keys: tuple[Key[WorkspaceSource], ...]

    def resolve(self, scope: PluginScope) -> Directory:
        mounts: list[Mount] = []
        claimed: dict[PurePath, str] = {}
        for key in self.keys:
            root = scope[key].take()
            _check_names(root, PurePath("/workspace"), key.name, claimed=claimed)
            mounts.extend(root.mounts)
        return Directory(*mounts)


def _check_names(
    directory: Directory,
    parent: PurePath,
    owner: str,
    *,
    claimed: dict[PurePath, str],
) -> None:
    for mount in directory.mounts:
        path = parent / mount.name
        label = f"{owner} ({type(mount.source).__name__})"
        if path in claimed:
            raise WorkspaceConflict(
                f"Duplicate mount {path.as_posix()!r}: {claimed[path]} and {label}"
            )
        claimed[path] = label
        if isinstance(mount.source, Directory):
            _check_names(mount.source, path, owner, claimed=claimed)
