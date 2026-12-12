from typing import Annotated, ClassVar

from pydantic import BaseModel, ConfigDict, Field
from pydantic.dataclasses import dataclass

from harnessed.plugin import InstallCommand

_PACKAGE_CONFIG = ConfigDict(strict=True, extra="forbid")


@dataclass(frozen=True, config=_PACKAGE_CONFIG)
class UvTool:
    """A normalized Python distribution and optional exact numeric release."""

    manager: ClassVar[str] = "uv"
    name: Annotated[str, Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=128)]
    version: Annotated[str, Field(pattern=r"^[0-9]+(\.[0-9]+)*$", max_length=64)] | None = None

    async def ensure(self, run: InstallCommand) -> None:
        # uv checks its own environment, including changes made through Shell.
        package = self.name if self.version is None else f"{self.name}=={self.version}"
        await run(
            [
                "uv",
                "tool",
                "install",
                "--no-config",
                "--no-python-downloads",
                "--no-build",
                "--",
                package,
            ]
        )


@dataclass(frozen=True, config=_PACKAGE_CONFIG)
class NpmTool:
    """An npm registry package installed in the sandbox's global prefix."""

    manager: ClassVar[str] = "npm"
    name: Annotated[
        str, Field(pattern=r"^(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*$", max_length=214)
    ]
    version: (
        Annotated[
            str,
            Field(pattern=r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$", max_length=64),
        ]
        | None
    ) = None

    async def ensure(self, run: InstallCommand) -> None:
        listing = await run(["npm", "ls", "--global", "--depth=0", "--json"])
        installed = _NpmListing.model_validate_json(listing).dependencies.get(self.name)
        if installed is not None and (self.version is None or installed.version == self.version):
            return
        release = self.version if self.version is not None else "latest"
        await run(
            [
                "npm",
                "install",
                "--global",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
                "--",
                f"{self.name}@{release}",
            ]
        )


@dataclass(frozen=True, config=_PACKAGE_CONFIG)
class AptPackage:
    """A Debian package, already in the image or installable by the sandbox user."""

    manager: ClassVar[str] = "apt"
    # Exclude apt's pattern metacharacters and trailing action modifiers.
    name: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]*[a-z0-9]$", max_length=128)]
    version: (
        Annotated[
            str, Field(pattern=r"^([0-9]+:)?[0-9]([a-zA-Z0-9.+~-]*[a-zA-Z0-9~])?$", max_length=128)
        ]
        | None
    ) = None

    async def ensure(self, run: InstallCommand) -> None:
        status = await run(
            ["dpkg-query", "-W", "-f=${db:Status-Status} ${Version}", "--", self.name],
            absent_code=1,
        )
        state, _, release = status.strip().partition(" ")
        if state == "installed" and (self.version is None or self.version == release):
            return
        package = self.name if self.version is None else f"{self.name}={self.version}"
        await run(
            [
                "apt-get",
                "install",
                "--yes",
                "--no-install-recommends",
                "--no-remove",
                "--",
                package,
            ]
        )


class _NpmPackage(BaseModel):
    version: str


class _NpmListing(BaseModel):
    dependencies: dict[str, _NpmPackage] = Field(default_factory=dict)
