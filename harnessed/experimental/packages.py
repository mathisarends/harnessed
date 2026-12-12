from typing import Annotated, ClassVar, Protocol

from pydantic import BaseModel, ConfigDict, Field
from pydantic.dataclasses import dataclass

from harnessed.plugin import InstallableSpec

_PACKAGE_CONFIG = ConfigDict(strict=True, extra="forbid")


class InstallCommand(Protocol):
    async def __call__(self, argv: list[str], *, absent_code: int | None = None) -> str:
        """Return sandbox stdout. Only an explicit absence code may fail and return empty text."""
        ...


class Recipe(InstallableSpec, Protocol):
    async def ensure(self, run: InstallCommand) -> None:
        """Ensure the declared requirement idempotently using the sandbox runner."""
        ...


@dataclass(frozen=True, config=_PACKAGE_CONFIG)
class PythonPackage:
    """A normalized Python distribution and optional exact numeric release."""

    name: Annotated[str, Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=128)]
    version: Annotated[str, Field(pattern=r"^[0-9]+(\.[0-9]+)*$", max_length=64)] | None = None

    @property
    def requirement(self) -> str:
        return self.name if self.version is None else f"{self.name}=={self.version}"


class UvTool(PythonPackage):
    manager: ClassVar[str] = "uv"

    async def ensure(self, run: InstallCommand) -> None:
        # uv checks its own environment, including changes made through Shell.
        await run(
            [
                "uv",
                "tool",
                "install",
                "--no-config",
                "--no-python-downloads",
                "--no-build",
                "--",
                self.requirement,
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


class PipPackage(PythonPackage):
    manager: ClassVar[str] = "pip"

    async def ensure(self, run: InstallCommand) -> None:
        await run(
            [
                "python3",
                "-P",
                "-m",
                "pip",
                "install",
                "--no-input",
                "--disable-pip-version-check",
                "--only-binary=:all:",
                "--",
                self.requirement,
            ]
        )


@dataclass(frozen=True, config=_PACKAGE_CONFIG)
class GoTool:
    manager: ClassVar[str] = "go"
    name: Annotated[
        str,
        Field(
            pattern=r"^[a-z0-9][a-z0-9.-]*\.[a-z0-9]+(/[A-Za-z0-9_][A-Za-z0-9_.-]*)+$",
            max_length=512,
        ),
    ]
    version: Annotated[str, Field(pattern=r"^v[0-9]+\.[0-9]+\.[0-9]+$", max_length=64)] | None

    def __post_init__(self) -> None:
        if "..." in self.name:
            raise ValueError("Go package patterns are not supported")

    async def ensure(self, run: InstallCommand) -> None:
        release = "latest" if self.version is None else self.version
        await run(["go", "install", f"{self.name}@{release}"])


@dataclass(frozen=True, config=_PACKAGE_CONFIG)
class CargoTool:
    manager: ClassVar[str] = "cargo"
    name: Annotated[str, Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_-]*$", max_length=64)]
    version: Annotated[str, Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$", max_length=64)] | None

    async def ensure(self, run: InstallCommand) -> None:
        argv = ["cargo", "install"]
        if self.version is not None:
            argv.extend(["--version", f"={self.version}"])
        await run([*argv, self.name])


class _NpmPackage(BaseModel):
    version: str


class _NpmListing(BaseModel):
    dependencies: dict[str, _NpmPackage] = Field(default_factory=dict)
