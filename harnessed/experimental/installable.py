from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import ClassVar, Self

from pydantic.dataclasses import dataclass as validated

from harnessed.kernel import run_sync
from harnessed.models.values import VALUE_CONFIG, NonEmptyText
from harnessed.plugin import Plugin

from .executables import Binary, BundleSource, RequiredCommand
from .packages import (
    AptPackage,
    CargoTool,
    GoTool,
    InstallCommand,
    NpmTool,
    PipPackage,
    Recipe,
    UvTool,
)


@dataclass(frozen=True, slots=True)
class Installable:
    type Run = InstallCommand

    _recipe: Recipe | BundleSource

    @property
    def manager(self) -> str:
        return self._recipe.manager

    @property
    def name(self) -> str:
        return self._recipe.name

    @property
    def version(self) -> str | None:
        return self._recipe.version

    @classmethod
    def uv(cls, name: str, version: str | None = None) -> Self:
        return cls(UvTool(name, version))

    @classmethod
    def pip(cls, name: str, version: str | None = None) -> Self:
        return cls(PipPackage(name, version))

    @classmethod
    def npm(cls, name: str, version: str | None = None) -> Self:
        return cls(NpmTool(name, version))

    @classmethod
    def apt(cls, name: str, version: str | None = None) -> Self:
        return cls(AptPackage(name, version))

    @classmethod
    def go(cls, package: str) -> Self:
        name, separator, version = package.partition("@")
        return cls(GoTool(name, version if separator else None))

    @classmethod
    def cargo(cls, name: str, version: str | None = None) -> Self:
        return cls(CargoTool(name, version))

    @classmethod
    def require(cls, name: str) -> Self:
        return cls(RequiredCommand(name))

    @classmethod
    def binary(cls, url: str, *, sha256: str, name: str | None = None) -> Self:
        return cls(Binary.download(url, sha256, name))

    @classmethod
    def bundled(cls, path: str | Path, *, name: str | None = None) -> Self:
        source = Path(path)
        return cls(BundleSource(source, source.name if name is None else name))

    @classmethod
    def custom(
        cls,
        name: str,
        *,
        ensure: Callable[[InstallCommand], Awaitable[None]],
        version: str | None = None,
    ) -> Self:
        return cls(_Custom(name, version, ensure))

    async def resolve(self, plugin: type[Plugin] | None) -> Recipe:
        if isinstance(self._recipe, BundleSource):
            return await run_sync(partial(self._recipe.snapshot, plugin))
        return self._recipe


@validated(frozen=True, config=VALUE_CONFIG)
class _Custom:
    manager: ClassVar[str] = "custom"
    name: NonEmptyText
    version: NonEmptyText | None
    callback: Callable[[InstallCommand], Awaitable[None]]

    async def ensure(self, run: InstallCommand) -> None:
        await self.callback(run)
