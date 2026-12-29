import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from harnessed.backends import (
    ProcessResult,
    ProcessState,
    RunningProcess,
    SupportsBackgroundCommands,
)
from harnessed.errors import SessionClosed
from harnessed.models import ToolResult, ToolStatus, result_content, to_dict
from harnessed.sessions.inbox import SessionInbox
from harnessed.tools import ToolError

logger = logging.getLogger(__name__)

_STATUS_BY_STATE = {
    ProcessState.RUNNING: ToolStatus.OK,
    ProcessState.TIMED_OUT: ToolStatus.TIMEOUT,
    ProcessState.CANCELLED: ToolStatus.CANCELLED,
    ProcessState.FAILED: ToolStatus.ERROR,
}


@dataclass(frozen=True, slots=True)
class CommandInfo:
    command_id: str
    argv: tuple[str, ...]
    state: ProcessState
    returncode: int | None


@dataclass(frozen=True, slots=True)
class CommandResult(CommandInfo):
    stdout: str
    stderr: str
    error: str | None


def command_result(value: CommandResult) -> ToolResult:
    if value.state == ProcessState.EXITED:
        status = ToolStatus.OK if value.returncode == 0 else ToolStatus.ERROR
    else:
        status = _STATUS_BY_STATE[value.state]
    return ToolResult(result_content(to_dict(value)), status, exit_code=value.returncode)


@dataclass(frozen=True, slots=True)
class _Command:
    id: str
    argv: tuple[str, ...]
    process: RunningProcess
    notification: asyncio.Task[None]

    def result(self) -> CommandResult:
        snapshot = self.process.snapshot()
        return CommandResult(
            self.id,
            self.argv,
            snapshot.state,
            snapshot.returncode,
            snapshot.stdout,
            snapshot.stderr,
            snapshot.error,
        )


class CommandPool:
    def __init__(self, backend: SupportsBackgroundCommands, capacity: int) -> None:
        self._backend = backend
        self.capacity = capacity
        self._commands: dict[str, _Command] = {}
        self._starting = asyncio.Lock()
        self._closing = False

    async def start(
        self,
        argv: list[str],
        *,
        cwd: Path,
        timeout_seconds: float,
        inbox: SessionInbox,
        wait_seconds: float = 0,
    ) -> CommandResult | ProcessResult:
        notify = asyncio.get_running_loop().create_future()
        async with self._starting:
            if self._closing:
                raise ToolError("Shell tools are closing")
            if len(self._commands) >= self.capacity:
                for key, command in self._commands.items():
                    if command.notification.done():
                        del self._commands[key]
                        break
                else:
                    raise ToolError("Background command limit reached; terminate a running command")
            process = await self._backend.start(argv, cwd=cwd, timeout_seconds=timeout_seconds)
            command_id = uuid4().hex
            notification = asyncio.create_task(
                self._notify(command_id, process, inbox, notify=notify),
                name=f"harnessed:shell:{command_id}",
            )
            command = _Command(command_id, tuple(argv), process, notification)
            self._commands[command.id] = command
        if wait_seconds > 0:
            result = await self._finish_in_foreground(command, notify, wait_seconds)
            if result is not None:
                return result
        notify.set_result(True)
        return command.result()

    async def _finish_in_foreground(
        self, command: _Command, notify: asyncio.Future[bool], wait_seconds: float
    ) -> CommandResult | ProcessResult | None:
        try:
            async with asyncio.timeout(wait_seconds):
                snapshot = await command.process.wait()
        except TimeoutError:
            return None
        except BaseException:
            notify.set_result(False)
            await command.process.terminate()
            self._commands.pop(command.id, None)
            raise
        notify.set_result(False)
        if snapshot.state is ProcessState.EXITED and snapshot.returncode is not None:
            self._commands.pop(command.id, None)
            return ProcessResult(snapshot.returncode, snapshot.stdout, snapshot.stderr)
        return command.result()

    def get(self, command_id: str) -> _Command:
        try:
            return self._commands[command_id]
        except KeyError:
            raise ToolError("Unknown command_id (another mount or evicted result)") from None

    def summaries(self) -> tuple[CommandInfo, ...]:
        summaries: list[CommandInfo] = []
        for command in self._commands.values():
            snapshot = command.process.snapshot()
            summaries.append(
                CommandInfo(command.id, command.argv, snapshot.state, snapshot.returncode)
            )
        return tuple(summaries)

    async def close(self) -> None:
        self._closing = True
        cleanup = asyncio.create_task(self._close())
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                continue
        cleanup.result()

    async def _notify(
        self,
        command_id: str,
        process: RunningProcess,
        inbox: SessionInbox,
        *,
        notify: asyncio.Future[bool],
    ) -> None:
        try:
            if not await notify:
                return
            snapshot = await process.wait()
            if not self._closing:
                await inbox.steer(
                    "Background shell command finished: "
                    + result_content(
                        {
                            "command_id": command_id,
                            "state": snapshot.state,
                            "returncode": snapshot.returncode,
                        }
                    )
                    + ". Use read_command to inspect its output."
                )
        except SessionClosed:
            pass
        except Exception:
            logger.exception("Could not deliver shell completion for %s", command_id)

    async def _close(self) -> None:
        async with self._starting:
            try:
                terminations = [command.process.terminate() for command in self._commands.values()]
                await asyncio.gather(*terminations)
            finally:
                notifications = [command.notification for command in self._commands.values()]
                await asyncio.gather(*notifications)
