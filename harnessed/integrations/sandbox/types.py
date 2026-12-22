from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Protocol, Self

from pydantic import Field, model_validator

from harnessed.errors import ConfigError
from harnessed.errors import SandboxError as SandboxError
from harnessed.filesystem import FilesystemBackend
from harnessed.plugin import PluginConfig
from harnessed.shell import ShellBackend
from harnessed.shell.contracts import EnvironmentVariables

BYTES_PER_MIB = 1_048_576


class NetworkAccess(StrEnum):
    NONE = "none"
    ENABLED = "enabled"


class WorkspaceMode(StrEnum):
    COPY = "copy"
    MOUNT = "mount"


class Workspace(PluginConfig):
    path: Path
    mode: WorkspaceMode = WorkspaceMode.COPY
    readonly: bool = False
    exclude: tuple[str, ...] = (".git", ".venv", ".env", ".env.*")

    @model_validator(mode="after")
    def validate_mode(self) -> Self:
        if self.mode is WorkspaceMode.COPY and self.readonly:
            raise ValueError("Read-only workspaces require mount mode")
        if self.mode is WorkspaceMode.MOUNT and self.exclude:
            raise ValueError("Mount mode does not support exclusions")
        return self

    @classmethod
    def copy_from(
        cls,
        path: str | Path,
        *,
        exclude: tuple[str, ...] = (".git", ".venv", ".env", ".env.*"),
    ) -> Self:
        return cls(path=Path(path), exclude=exclude)

    @classmethod
    def mount(cls, path: str | Path, *, readonly: bool = True) -> Self:
        return cls(path=Path(path), mode=WorkspaceMode.MOUNT, readonly=readonly, exclude=())


class SandboxLimits(PluginConfig):
    cpus: float = Field(default=1.0, gt=0)
    memory_mb: int = Field(default=512, ge=64)
    max_processes: int = Field(default=128, ge=8)
    workspace_mb: int = Field(default=128, ge=1)
    tmp_mb: int = Field(default=64, ge=1)
    max_transfer_bytes: int = Field(default=16_777_216, ge=256)


class SandboxConfig(PluginConfig):
    workspace: Workspace
    network: NetworkAccess = NetworkAccess.NONE
    env: EnvironmentVariables = Field(default_factory=dict)
    limits: SandboxLimits = Field(default_factory=SandboxLimits)
    max_output_bytes: int = Field(default=1_048_576, ge=256)
    startup_timeout_seconds: float = Field(default=60.0, gt=0, le=600)


@dataclass(frozen=True, slots=True)
class ProcessOutput:
    returncode: int
    stdout: bytes
    stderr: bytes


class SandboxBackend(Protocol):
    """Own one isolated workspace and its typed services for a single mount.

    start returns only after both services are ready and configured isolation and
    resource controls are enforced. Service operations handle later connection
    loss without replaying commands. aclose must be idempotent after partial
    startup and invalidate previously obtained services.
    """

    async def start(self, config: SandboxConfig) -> None:
        """Establish and verify readiness before exposing shell or filesystem."""
        ...

    @property
    def shell(self) -> ShellBackend:
        """Return the ready workspace's shell; fail before readiness or after close."""
        ...

    @property
    def filesystem(self) -> FilesystemBackend:
        """Return the ready workspace's filesystem; fail before readiness or after close."""
        ...

    async def aclose(self) -> None:
        """Idempotently release isolation and invalidate services, even after partial startup."""
        ...


def environment(values: Mapping[str, str]) -> dict[str, str]:
    home = values.get("HOME", "/tmp")
    tools = f"{home}/.local"
    result = {
        "PATH": f"/usr/local/bin:/usr/bin:/bin:{tools}/bin",
        "HOME": home,
        "NPM_CONFIG_PREFIX": tools,
        "GOBIN": f"{tools}/bin",
        "CARGO_INSTALL_ROOT": tools,
    }
    for key, value in values.items():
        if not key or "=" in key or "\0" in key or "\0" in value:
            raise ConfigError("Invalid sandbox environment variable")
        result[key] = value
    return result


def workspace_path(path: str) -> PurePosixPath:
    value = PurePosixPath(path)
    if "\0" in path or "\\" in path or ":" in path or value.is_absolute() or ".." in value.parts:
        raise ConfigError(f"Expected a workspace-relative path: {path}")
    return PurePosixPath("/workspace") / value
