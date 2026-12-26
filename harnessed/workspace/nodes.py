from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from harnessed.errors import ConfigError, DeclarationError

from .encoding import ReplayIterator, write_rows


@dataclass(frozen=True, slots=True)
class Text:
    content: str | Callable[[], str]


@dataclass(frozen=True, slots=True)
class Json:
    value: object


@dataclass(frozen=True, slots=True)
class JsonLines:
    rows: Iterable[object] | Callable[[], Iterable[object]]
    _replay: ReplayIterator | None = field(init=False, default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if isinstance(self.rows, Iterator):
            object.__setattr__(self, "_replay", ReplayIterator(self.rows))

    def write(self, append: Callable[[bytes], None]) -> None:
        if self._replay is not None:
            self._replay(append)
            return
        rows = self.rows if isinstance(self.rows, Iterable) else self.rows()
        write_rows(rows, append)


@dataclass(frozen=True, slots=True)
class Blob:
    content: bytes | Callable[[], bytes | IO[bytes]]


@dataclass(frozen=True, slots=True)
class LocalDirectory:
    path: str | Path
    exclude: tuple[str, ...] = (".git", ".venv", ".env", ".env.*")


@dataclass(frozen=True, slots=True, init=False)
class Directory:
    mounts: tuple[Mount, ...]

    def __init__(self, *mounts: Mount) -> None:
        _check_mounts(mounts)
        object.__setattr__(self, "mounts", mounts)


class Scratch(Directory):
    def __init__(self) -> None:
        super().__init__()


type WorkspaceNode = Directory | LocalDirectory | Text | Json | JsonLines | Blob


@dataclass(frozen=True, slots=True)
class Mount:
    name: str
    source: WorkspaceNode

    def __post_init__(self) -> None:
        _check_name(self.name)
        if not isinstance(self.source, Directory | LocalDirectory | Text | Json | JsonLines | Blob):
            raise DeclarationError(f"Invalid workspace source for {self.name!r}")


def _check_mounts(mounts: tuple[Mount, ...]) -> None:
    if not all(isinstance(mount, Mount) for mount in mounts):
        raise DeclarationError("Directory expects Mount entries")


def _check_name(name: str) -> None:
    if not isinstance(name, str) or name in ("", ".", "..") or any(c in name for c in "/\\:\0"):
        raise ConfigError(f"Expected a single workspace name, got {name!r}")
