from enum import StrEnum
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from pydantic.dataclasses import dataclass

from .values import VALUE_CONFIG


class ExecutionKind(StrEnum):
    SHELL = "shell"
    FILESYSTEM = "filesystem"
    EXTERNAL = "external"


@dataclass(frozen=True, config=VALUE_CONFIG, kw_only=True)
class WorkspaceExecution:
    """Backend-owned workspace coordinates and enforced limits, when known."""

    environment: str
    workspace_root: str | None = None
    network: str | None = None
    workspace_readonly: bool | None = None


@dataclass(frozen=True, config=VALUE_CONFIG, kw_only=True)
class ShellExecution(WorkspaceExecution):
    kind: Literal[ExecutionKind.SHELL] = ExecutionKind.SHELL
    working_directory: str

    @property
    def cwd(self) -> Path:
        return Path(self.working_directory)


@dataclass(frozen=True, config=VALUE_CONFIG, kw_only=True)
class FilesystemExecution(WorkspaceExecution):
    kind: Literal[ExecutionKind.FILESYSTEM] = ExecutionKind.FILESYSTEM


@dataclass(frozen=True, config=VALUE_CONFIG, kw_only=True)
class ExternalExecution:
    kind: Literal[ExecutionKind.EXTERNAL] = ExecutionKind.EXTERNAL
    server: str
    tool: str


type ExecutionContext = ShellExecution | FilesystemExecution | ExternalExecution


@runtime_checkable
class ShellExecutionProvider(Protocol):
    def shell_execution(self, cwd: Path) -> ShellExecution:
        """Describe the same directory and limits that run() will use."""
        ...


@runtime_checkable
class FilesystemExecutionProvider(Protocol):
    def filesystem_execution(self) -> FilesystemExecution:
        """Describe the namespace used to interpret workspace-relative paths."""
        ...


@runtime_checkable
class ToolExecutionProvider(Protocol):
    def review_execution(self, action: StrEnum | None) -> ExecutionContext | None:
        """Describe the captured registration's execution target for this action."""
        ...
