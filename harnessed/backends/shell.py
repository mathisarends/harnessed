from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Protocol, runtime_checkable

from pydantic import AfterValidator, PlainSerializer

type EnvironmentVariables = Annotated[
    Mapping[str, str],
    AfterValidator(MappingProxyType),
    PlainSerializer(dict, return_type=dict[str, str]),
]


@dataclass(frozen=True, slots=True)
class ProcessResult:
    returncode: int
    stdout: str
    stderr: str


class Shell(Protocol):
    """Run argv with a deadline including queueing, launch and execution.

    Expiry raises TimeoutError; cancellation propagates CancelledError after
    owned cleanup. Failed commands must never be replayed automatically.
    Configure environment and capture limits on the implementation itself.
    """

    async def run(
        self, argv: list[str], *, cwd: Path = Path(), timeout_seconds: float = 30.0
    ) -> ProcessResult:
        """Run argv from the workspace root by default, with a 30-second default timeout."""
        ...


@runtime_checkable
class SupportsNetworkCommands(Shell, Protocol):
    """Optional capability of a workspace that keeps ordinary commands offline."""

    async def run_with_network(
        self, argv: list[str], *, cwd: Path, timeout_seconds: float
    ) -> ProcessResult:
        """Run argv under the contract of run(), with network access for this command alone.

        No other process of the workspace may reach the network meanwhile, and access
        ends before this returns or raises. Raise NetworkUnavailable when the command
        was not started because that cannot be guaranteed.
        """
        ...


class ProcessState(StrEnum):
    RUNNING = "running"
    EXITED = "exited"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class ProcessSnapshot:
    state: ProcessState
    returncode: int | None
    stdout: str
    stderr: str
    error: str | None = None


class RunningProcess(Protocol):
    """One owned command. Terminal snapshots are available after cleanup finishes.

    Cancelling wait() must leave the command running. terminate() is idempotent,
    kills descendants and drains cleanup before returning. write() sends UTF-8
    input, optionally followed by EOF. Output remains bounded while running.
    """

    def snapshot(self) -> ProcessSnapshot:
        """Return bounded current output and state without consuming output."""
        ...

    async def wait(self) -> ProcessSnapshot:
        """Wait for a terminal snapshot after cleanup; cancelling this wait leaves it running."""
        ...

    async def write(self, text: str, *, eof: bool = False) -> None:
        """Send UTF-8 input and optionally EOF to the running process."""
        ...

    async def terminate(self) -> ProcessSnapshot:
        """Idempotently kill the process tree and return its terminal snapshot after cleanup."""
        ...


@runtime_checkable
class SupportsBackgroundCommands(Shell, Protocol):
    """Optional interactive capability, independent of the foreground contract.

    start() returns promptly without waiting for exit. Cancellation during start
    must clean up any launched process. A returned handle owns its deadline and
    process tree until termination, including after its parent tool call ends.
    """

    async def start(self, argv: list[str], *, cwd: Path, timeout_seconds: float) -> RunningProcess:
        """Launch within timeout seconds and return an owned handle without waiting for exit."""
        ...
