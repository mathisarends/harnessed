import asyncio
import base64
import json
from collections.abc import Sequence
from pathlib import Path, PurePath
from typing import Protocol

from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter, ValidationError

from harnessed.errors import ConfigError, SandboxError, SandboxTimeout
from harnessed.filesystem import FileStat, SearchResult
from harnessed.integrations.sandbox.types import SandboxConfig, WorkspaceMode, workspace_path
from harnessed.models import FilesystemExecution, ShellExecution
from harnessed.shell import ProcessResult

from .process import ProcessOutput, QueueTimeout, finish
from .worker import Operation, Request


class WorkerTransport(Protocol):
    async def aclose(self) -> None:
        """Release the transport and owned processes, including partial startup."""
        ...

    async def exchange(
        self, request: Request, *, timeout_seconds: float, max_output_bytes: int
    ) -> ProcessOutput:
        """Exchange one request within a timeout in seconds and a byte capture limit.

        The timeout exceeds the deadline inside a command request, so the worker can
        stop the command and report it. Raise QueueTimeout when nothing was sent.
        """
        ...


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: JsonValue
    error: str | None
    error_type: str | None


class _CommandResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool


class WorkerClient:
    def __init__(
        self, transport: WorkerTransport, config: SandboxConfig, *, environment: str | None = None
    ) -> None:
        self.transport = transport
        self.config = config
        self._environment = type(transport).__name__ if environment is None else environment

    def filesystem_execution(self) -> FilesystemExecution:
        return FilesystemExecution(
            environment=self._environment,
            workspace_root=_WORKSPACE_ROOT,
            workspace_readonly=self.config.workspace.readonly,
            network=self.config.network,
        )

    def shell_execution(self, cwd: Path) -> ShellExecution:
        return ShellExecution(
            environment=self._environment,
            workspace_root=_WORKSPACE_ROOT,
            workspace_readonly=self.config.workspace.readonly,
            network=self.config.network,
            working_directory=workspace_path(cwd.as_posix()).as_posix(),
        )

    async def initialize(self, seed: bytes | None) -> None:
        if seed is None:
            request = self._file_request(
                Operation.STAT, Path(), timeout_seconds=self.config.startup_timeout_seconds
            )
            info = await self.request(request, TypeAdapter(FileStat))
            if not info.is_dir:
                raise SandboxError("Sandbox workspace is not a directory")
            return
        request = Request(
            operation=Operation.IMPORT,
            text=base64.b64encode(seed).decode("ascii"),
            max_transfer_bytes=self.config.limits.archive_bytes,
            timeout_seconds=self.config.startup_timeout_seconds,
        )
        await self.request(request, TypeAdapter(type(None)))

    async def snapshot_bytes(self) -> bytes:
        if self.config.workspace.mode is WorkspaceMode.MOUNT:
            raise SandboxError("Cannot snapshot a mounted host directory")
        maximum = self.config.limits.archive_bytes
        request = Request(operation=Operation.SNAPSHOT, max_transfer_bytes=maximum)
        value = await self.request(request, TypeAdapter(str))
        data = base64.b64decode(value, validate=True)
        if len(data) > maximum:
            raise SandboxError("Workspace snapshot exceeds byte limit")
        return data

    async def run(
        self, argv: Sequence[str], *, cwd: Path = Path(), timeout_seconds: float = 30.0
    ) -> ProcessResult:
        if not argv or not 0 < timeout_seconds <= 600:
            raise ConfigError("Commands require argv and a timeout in (0, 600]")
        request = Request(
            operation=Operation.RUN,
            argv=tuple(argv),
            path=cwd.as_posix(),
            timeout_seconds=timeout_seconds,
            max_output_bytes=self.config.max_output_bytes,
        )
        result = await self.request(
            request, TypeAdapter(_CommandResult), grace_seconds=_REPORT_GRACE_SECONDS
        )
        if result.timed_out:
            raise SandboxTimeout(
                f"Sandbox command exceeded its deadline of {timeout_seconds:g} seconds "
                "and was stopped",
                stdout=result.stdout,
                stderr=result.stderr,
            )
        return ProcessResult(result.returncode, result.stdout, result.stderr)

    async def read(self, path: str | PurePath, *, offset: int = 0, limit: int | None = None) -> str:
        request = self._file_request(Operation.READ, path, offset=offset, limit=limit)
        return await self.request(request, TypeAdapter(str))

    async def read_bytes(self, path: str | PurePath, *, limit: int | None = None) -> bytes:
        if limit is not None and limit < 0:
            raise ConfigError("File ranges must be non-negative")
        request = self._file_request(Operation.READ_BYTES, path, limit=limit)
        value = await self.request(request, TypeAdapter(str))
        try:
            data = base64.b64decode(value, validate=True)
        except ValueError as error:
            await finish(self.transport.aclose())
            raise SandboxError("Invalid sandbox binary response") from error
        if len(data) > self.config.limits.max_transfer_bytes:
            await finish(self.transport.aclose())
            raise SandboxError("File response exceeds max_transfer_bytes")
        return data if limit is None else data[:limit]

    async def write(self, path: str | PurePath, text: str) -> None:
        if len(text.encode("utf-8")) > self.config.limits.max_transfer_bytes:
            raise ConfigError("File write exceeds max_transfer_bytes")
        await self.request(
            self._file_request(Operation.WRITE, path, text=text), TypeAdapter(type(None))
        )

    async def list(self, path: str | PurePath) -> Sequence[FileStat]:
        return await self.request(
            self._file_request(Operation.LIST, path), TypeAdapter(list[FileStat])
        )

    async def glob(self, pattern: str, *, limit: int = 1000) -> Sequence[PurePath]:
        request = self._file_request(Operation.GLOB, Path(pattern), limit=limit)
        result = await self.request(request, TypeAdapter(list[str]))
        return tuple(Path(path) for path in result)

    async def grep(self, query: str, *, pattern: str = "**/*", limit: int = 100) -> SearchResult:
        if not query or not 1 <= limit <= 500:
            raise ConfigError("Search requires a non-empty query and a limit in [1, 500]")
        if len(query.encode("utf-8")) > self.config.limits.max_transfer_bytes:
            raise ConfigError("Search query exceeds max_transfer_bytes")
        request = self._file_request(Operation.GREP, Path(pattern), text=query, limit=limit)
        return await self.request(request, TypeAdapter(SearchResult))

    async def stat(self, path: str | PurePath) -> FileStat:
        return await self.request(self._file_request(Operation.STAT, path), TypeAdapter(FileStat))

    async def exists(self, path: str | PurePath) -> bool:
        return await self.request(self._file_request(Operation.EXISTS, path), TypeAdapter(bool))

    async def delete(self, path: str | PurePath) -> None:
        await self.request(self._file_request(Operation.DELETE, path), TypeAdapter(type(None)))

    async def replace(self, path: str | PurePath, old: str, new: str) -> None:
        request = self._file_request(Operation.REPLACE, path, old=old, new=new)
        await self.request(request, TypeAdapter(type(None)))

    async def request[T](
        self, request: Request, adapter: TypeAdapter[T], *, grace_seconds: float = 0.0
    ) -> T:
        workspace_path(request.path)
        limit = (
            6 * max(self.config.limits.max_transfer_bytes, self.config.max_output_bytes) + 65_536
        )
        try:
            output = await self.transport.exchange(
                request,
                timeout_seconds=request.timeout_seconds + grace_seconds,
                max_output_bytes=limit,
            )
            if output.returncode:
                detail = output.stderr.decode("utf-8", errors="replace")[:2000]
                raise SandboxError(f"Sandbox worker exited with {output.returncode}: {detail}")
            reply = _Reply.model_validate_json(output.stdout)
        except QueueTimeout:
            raise
        except ValidationError as error:
            await finish(self.transport.aclose())
            raise SandboxError("Invalid sandbox worker envelope") from error
        except (asyncio.CancelledError, TimeoutError, SandboxError):
            await finish(self.transport.aclose())
            raise
        if reply.error is not None:
            errors: dict[str, type[Exception]] = {
                "FileNotFoundError": FileNotFoundError,
                "PermissionError": PermissionError,
                "IsADirectoryError": IsADirectoryError,
                "NotADirectoryError": NotADirectoryError,
                "UnicodeDecodeError": UnicodeError,
                "ValueError": ValueError,
            }
            raise errors.get(reply.error_type or "", SandboxError)(reply.error)
        try:
            return adapter.validate_json(json.dumps(reply.value), strict=True)
        except ValidationError as error:
            await finish(self.transport.aclose())
            raise SandboxError("Invalid sandbox worker response") from error

    def _file_request(
        self, operation: Operation, path: str | PurePath, **values: JsonValue
    ) -> Request:
        data = {
            "operation": operation,
            "path": path if isinstance(path, str) else path.as_posix(),
            "max_transfer_bytes": self.config.limits.max_transfer_bytes,
            **values,
        }
        return _REQUEST_ADAPTER.validate_python(data)


_REQUEST_ADAPTER = TypeAdapter(Request)
_WORKSPACE_ROOT = "/workspace"
_REPORT_GRACE_SECONDS = 5.0
