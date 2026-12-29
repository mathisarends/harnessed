from pathlib import Path
from typing import assert_type

from harnessed.backends import (
    LocalShell,
    ProcessSnapshot,
    ProcessState,
    RunningProcess,
    SupportsBackgroundCommands,
)
from harnessed.plugins import BackgroundCommands, ShellTools
from harnessed.plugins.shell import CommandResult

backend: SupportsBackgroundCommands = LocalShell()
ShellTools(background=BackgroundCommands(timeout_seconds=60, max_commands=4))


async def inspect_backend() -> None:
    process = await backend.start(["example"], cwd=Path(), timeout_seconds=10)
    assert_type(process, RunningProcess)
    assert_type(process.snapshot(), ProcessSnapshot)
    assert_type(process.snapshot().state, ProcessState)
    await process.write("input", eof=True)
    assert_type(await process.wait(), ProcessSnapshot)
    assert_type(await process.terminate(), ProcessSnapshot)


def inspect_command(result: CommandResult) -> None:
    assert_type(result.command_id, str)
    assert_type(result.argv, tuple[str, ...])
    assert_type(result.returncode, int | None)
