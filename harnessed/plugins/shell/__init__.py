import asyncio
from collections.abc import Awaitable, Mapping
from dataclasses import replace
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Self

from pydantic import Field, model_validator
from pydantic.fields import FieldInfo

from harnessed.errors import CommandTimeout, ConfigError, NetworkUnavailable
from harnessed.hooks import Denial, Next, SessionClosing, ToolPolicy
from harnessed.kernel import Inject, PluginScope, hook, needs
from harnessed.models import (
    Decision,
    ShellExecution,
    ShellExecutionProvider,
    ToolResult,
    ToolStatus,
    result_content,
    to_dict,
)
from harnessed.plugin import Plugin, PluginConfig
from harnessed.prompts import Instructions
from harnessed.sessions.inbox import SessionInbox
from harnessed.shell import (
    BackgroundShellBackend,
    NetworkShellBackend,
    ProcResult,
    ShellBackend,
)
from harnessed.tools import ToolContext, ToolError, ToolParameter, ToolRegistry, tool

from .background import BackgroundCommands, CommandInfo, CommandResult, command_result


class ShellAction(StrEnum):
    EXECUTE = "execute"
    START = "start"
    READ_OUTPUT = "read_output"
    WRITE_INPUT = "write_input"
    TERMINATE = "terminate"
    LIST = "list"


_Argv = Annotated[list[str], Field(min_length=1)]
_CommandSeconds = Annotated[float, Field(gt=0, le=600)]


def proc_result(value: ProcResult) -> ToolResult:
    return ToolResult(
        result_content(to_dict(value)),
        ToolStatus.OK if value.returncode == 0 else ToolStatus.ERROR,
        exit_code=value.returncode,
    )


_COMMAND_INSTRUCTIONS = Instructions(
    text=("Run executables with argv. Filter large output and check exit codes before continuing.")
)
_BACKGROUND_INSTRUCTIONS = Instructions(
    text=(
        "run_command returns a command_id and live output if work continues. "
        "Use start_command to skip the initial wait. "
        "Completion arrives through the session inbox, including while idle. "
        "read_command inspects live output; write_command sends stdin or EOF; "
        "terminate_command kills a dead end before retrying. list_commands finds retained IDs."
    )
)
_NETWORK_INSTRUCTIONS = Instructions(
    text=(
        "Commands have no network access. If one needs it, use run_command with network=True "
        "and a reason. If the request is denied, find a way without network."
    )
)
_NETWORK_ENABLED = "enabled"
_REASON_REQUIRED = "network=True needs a reason for whoever decides about it"
_MAX_BACKGROUND_COMMANDS = 32
_INITIAL_WAIT_SECONDS = 10.0


class ShellConfig(PluginConfig):
    cwd: Path = Path()
    timeout_seconds: Annotated[float, Field(gt=0, le=600)] = 30.0
    max_timeout_seconds: Annotated[float, Field(gt=0, le=600)] = 600.0
    background: bool = False
    background_wait_seconds: Annotated[float, Field(gt=0, le=600)] | None = None
    background_timeout_seconds: Annotated[float, Field(gt=0, le=600)] | None = None
    max_background_commands: Annotated[int, Field(ge=1)] | None = None
    network_on_request: bool = False

    @model_validator(mode="after")
    def validate_options(self) -> Self:
        if self.timeout_seconds > self.max_timeout_seconds:
            raise ValueError("timeout_seconds must not exceed max_timeout_seconds")
        lifetime = self.background_timeout_seconds
        if not self.background and (
            lifetime is not None
            or self.max_background_commands is not None
            or self.background_wait_seconds is not None
        ):
            raise ValueError("Background options require background=True")
        if lifetime is not None and lifetime > self.max_timeout_seconds:
            raise ValueError("background_timeout_seconds must not exceed max_timeout_seconds")
        return self


class Shell(Plugin[ShellConfig], slot="shell"):
    backend = needs(ShellBackend)

    def __init__(
        self,
        cwd: str | Path = ".",
        *,
        timeout_seconds: float = 30.0,
        max_timeout_seconds: float = 600.0,
        background: bool = False,
        background_wait_seconds: float | None = None,
        background_timeout_seconds: float | None = None,
        max_background_commands: int | None = None,
        network_on_request: bool = False,
    ) -> None:
        super().__init__(
            config=ShellConfig(
                cwd=Path(cwd),
                timeout_seconds=timeout_seconds,
                max_timeout_seconds=max_timeout_seconds,
                background=background,
                background_wait_seconds=background_wait_seconds,
                background_timeout_seconds=background_timeout_seconds,
                max_background_commands=max_background_commands,
                network_on_request=network_on_request,
            )
        )

    def review_execution(
        self, action: StrEnum | None, arguments: Mapping[str, object]
    ) -> ShellExecution | None:
        if not isinstance(self.backend, ShellExecutionProvider):
            return None
        if action not in (ShellAction.EXECUTE, ShellAction.START):
            return None
        execution = self.backend.shell_execution(self.cwd)
        if action is ShellAction.EXECUTE and self._requests_network(arguments):
            return replace(execution, network=_NETWORK_ENABLED)
        return execution

    def instructions(self) -> tuple[Instructions, ...]:
        instructions = [_COMMAND_INSTRUCTIONS]
        if self.config.background:
            instructions.append(_BACKGROUND_INSTRUCTIONS)
        if self.config.network_on_request:
            instructions.append(_NETWORK_INSTRUCTIONS)
        return tuple(instructions)

    async def setup(self, scope: PluginScope) -> None:
        self.cwd = self.config.cwd
        registry = scope[ToolRegistry]
        registry.result_converter(ProcResult, proc_result, structured=True, owner=scope)
        if self.config.network_on_request:
            if not isinstance(self.backend, NetworkShellBackend):
                raise ConfigError(
                    "Shell(network_on_request=True) requires a workspace that can give a single "
                    "command network access, such as DockerSandbox"
                )
            self._network = self.backend
        if not self.config.background:
            return
        if not isinstance(self.backend, BackgroundShellBackend):
            raise ConfigError(
                "Shell(background=True) requires a workspace that supports background commands; "
                "the mounted one only runs commands to completion"
            )
        limit = self.config.max_background_commands
        self._commands = BackgroundCommands(
            self.backend, limit if limit is not None else _MAX_BACKGROUND_COMMANDS
        )
        scope.effect(self._commands.close)
        scope.on(SessionClosing, self._close_commands)
        registry.result_converter(CommandResult, command_result, structured=True, owner=scope)

    async def _close_commands(self, _event: SessionClosing) -> None:
        await self._commands.close()

    def _runs_in_background(self) -> bool:
        return self.config.background

    def _offers_network(self) -> bool:
        return self.config.network_on_request

    def _requests_network(self, arguments: Mapping[str, object]) -> bool:
        return self.config.network_on_request and arguments.get("network", False) is not False

    @hook(ToolPolicy)
    async def _ask_for_network(
        self, event: ToolPolicy, next_: Next[Decision | Denial]
    ) -> Decision | Denial:
        answer = await next_()
        if answer is Decision.DENY or isinstance(answer, Denial):
            return answer
        arguments = event.call.arguments
        if not event.matches(ShellAction.EXECUTE) or not self._requests_network(arguments):
            return answer
        if not arguments.get("reason"):
            return Denial(_REASON_REQUIRED)
        return answer.restrict(Decision.ASK)

    def _command_fields(self) -> Mapping[str, FieldInfo]:
        return {"timeout_seconds": Field(le=self.config.max_timeout_seconds)}

    def _limit(self, requested: float | None, default: float) -> float:
        limit = requested if requested is not None else default
        if limit > self.config.max_timeout_seconds:
            raise ToolError(
                f"timeout_seconds must not exceed {self.config.max_timeout_seconds:g} seconds"
            )
        return limit

    @tool(
        deferred=False,
        action=ShellAction.EXECUTE,
        timeout_seconds=600,
        parameter_fields=_command_fields,
        description="Run argv without shell expansion. Output and execution time are bounded.",
    )
    async def run_command(
        self,
        argv: _Argv,
        timeout_seconds: _CommandSeconds | None = None,
        *,
        network: Annotated[
            bool,
            Field(description="Ask to run this one command with network access."),
            ToolParameter(when=_offers_network),
        ] = False,
        reason: Annotated[
            str | None,
            Field(
                max_length=500,
                description="Required with network=True: why the command needs the network.",
            ),
            ToolParameter(when=_offers_network),
        ] = None,
        inbox: Inject[SessionInbox | None] = None,
    ) -> ProcResult | CommandResult | ToolResult:
        if network:
            if not reason:
                raise ToolError(_REASON_REQUIRED)
            return await self._run_with_network(
                argv, self._limit(timeout_seconds, self.config.timeout_seconds)
            )
        if self.config.background:
            if inbox is None:
                raise ToolError("Background commands require a session inbox")
            wait = self.config.background_wait_seconds
            lifetime = self.config.background_timeout_seconds
            return await self._commands.start(
                argv,
                cwd=self.cwd,
                timeout_seconds=self._limit(
                    timeout_seconds, self.config.timeout_seconds if lifetime is None else lifetime
                ),
                inbox=inbox,
                wait_seconds=wait if wait is not None else _INITIAL_WAIT_SECONDS,
            )
        limit = self._limit(timeout_seconds, self.config.timeout_seconds)
        return await _completed(self.backend.run(argv, cwd=self.cwd, timeout_seconds=limit))

    async def _run_with_network(
        self, argv: list[str], timeout_seconds: float
    ) -> ProcResult | ToolResult:
        try:
            return await _completed(
                self._network.run_with_network(argv, cwd=self.cwd, timeout_seconds=timeout_seconds)
            )
        except NetworkUnavailable as error:
            raise ToolError(str(error)) from error

    def _lifetime(self, timeout_seconds: float | None) -> float:
        lifetime = self.config.background_timeout_seconds
        return self._limit(
            timeout_seconds, lifetime if lifetime is not None else self.config.max_timeout_seconds
        )

    @tool(
        deferred=False,
        action=ShellAction.START,
        timeout_seconds=600,
        parameter_fields=_command_fields,
        when=_runs_in_background,
        description=(
            "Start argv without shell expansion and return a command_id without "
            "waiting for exit.\n\n"
            "Completion notifies the agent. Use read_command for live output, "
            "write_command for stdin and terminate_command to stop a dead end. The "
            "timeout bounds the command's entire lifetime, independently of this tool "
            "call."
        ),
    )
    async def start_command(
        self,
        argv: _Argv,
        timeout_seconds: _CommandSeconds | None = None,
        *,
        context: Inject[ToolContext],
    ) -> CommandResult:
        result = await self._commands.start(
            argv, cwd=self.cwd, timeout_seconds=self._lifetime(timeout_seconds), inbox=context.inbox
        )
        assert isinstance(result, CommandResult)
        return result

    @tool(
        deferred=False,
        action=ShellAction.READ_OUTPUT,
        readonly=True,
        parallel=True,
        timeout_seconds=35,
        when=_runs_in_background,
        description=(
            "Read bounded stdout/stderr and state, optionally waiting up to 30 "
            "seconds for exit.\n\n"
            "Repeated reads return snapshots without consuming output. A cancelled "
            "read or an expired wait leaves the background command running."
        ),
    )
    async def read_command(
        self, command_id: str, wait_seconds: Annotated[float, Field(ge=0, le=30)] = 0.0
    ) -> CommandResult:
        command = self._commands.get(command_id)
        if wait_seconds:
            try:
                async with asyncio.timeout(wait_seconds):
                    await command.process.wait()
            except TimeoutError:
                pass
        return command.result()

    @tool(
        deferred=False,
        action=ShellAction.WRITE_INPUT,
        when=_runs_in_background,
        description=(
            "Write UTF-8 text to background stdin; eof=True closes stdin after this "
            "input.\n\n"
            "This is a pipe, not a terminal: use terminate_command to kill a command."
        ),
    )
    async def write_command(
        self,
        command_id: str,
        text: Annotated[str, Field(max_length=65536)] = "",
        *,
        eof: bool = False,
    ) -> CommandResult:
        command = self._commands.get(command_id)
        await command.process.write(text, eof=eof)
        return command.result()

    @tool(
        deferred=False,
        action=ShellAction.TERMINATE,
        timeout_seconds=600,
        when=_runs_in_background,
        description=(
            "Kill a background command and its descendants, draining cleanup before "
            "returning.\n\n"
            "Safe to repeat on a completed command. Use a fresh start_command to "
            "retry."
        ),
    )
    async def terminate_command(self, command_id: str) -> CommandResult:
        command = self._commands.get(command_id)
        await command.process.terminate()
        return command.result()

    @tool(
        deferred=False,
        action=ShellAction.LIST,
        readonly=True,
        parallel=True,
        when=_runs_in_background,
        description="List this mount's retained command IDs, argv, states and exit codes.",
    )
    def list_commands(self) -> tuple[CommandInfo, ...]:
        return self._commands.summaries()


__all__ = [
    "CommandInfo",
    "CommandResult",
    "Shell",
    "ShellAction",
    "ShellConfig",
    "proc_result",
]


async def _completed(command: Awaitable[ProcResult]) -> ProcResult | ToolResult:
    try:
        return await command
    except CommandTimeout as error:
        return ToolResult(
            result_content(
                {
                    "state": "timed_out",
                    "stdout": error.stdout,
                    "stderr": error.stderr,
                    "error": str(error),
                }
            ),
            ToolStatus.TIMEOUT,
        )
