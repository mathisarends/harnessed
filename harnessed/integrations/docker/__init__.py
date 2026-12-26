import json
from collections.abc import Mapping
from dataclasses import dataclass
from functools import partial
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError

from harnessed.errors import ConfigError
from harnessed.integrations.sandbox import (
    NetworkAccess,
    Sandbox,
    SandboxConfig,
    SandboxError,
    SandboxLimits,
    Workspace,
    WorkspaceMode,
)
from harnessed.integrations.sandbox.transport import (
    ProcessOutput,
    Request,
    RuntimeState,
    WorkerRuntime,
    encode,
    finish,
    run_process,
    worker_source,
)
from harnessed.integrations.sandbox.types import BYTES_PER_MIB, environment
from harnessed.integrations.sandbox.workspace import seed_archive, source_root
from harnessed.kernel import run_sync

from .network import DockerClient, RequestGate


@dataclass(frozen=True, slots=True)
class DockerCommands:
    executable: str = "docker"
    runtime: str | None = None
    python: str = "python3"


class _EngineInfo(BaseModel):
    os: Literal["linux"] = Field(alias="OSType")
    memory: Literal[True] = Field(alias="MemoryLimit")
    swap: Literal[True] = Field(alias="SwapLimit")
    processes: Literal[True] = Field(alias="PidsLimit")
    cpu: Literal[True] = Field(alias="CpuCfsQuota")


class DockerRuntime(WorkerRuntime):
    def __init__(
        self,
        *,
        image: str,
        commands: DockerCommands = DockerCommands(),
    ) -> None:
        super().__init__()
        if not image or image.startswith("-"):
            raise ConfigError("An explicit container image is required")
        self.image = image
        self.executable = commands.executable
        self.runtime = commands.runtime
        self.python = commands.python
        self.name = f"harnessed-{uuid4().hex}"
        self._gate = RequestGate()
        self._attempted = False
        self._removed = False
        self._script: str | None = None

    @property
    def closed(self) -> bool:
        return self._state is RuntimeState.CLOSED

    async def command(self, argv: list[str], *, timeout_seconds: float = 30.0) -> ProcessOutput:
        return await run_process([self.executable, *argv], timeout_seconds=timeout_seconds)

    async def start(self, config: SandboxConfig) -> None:
        client = self._begin_start(config)
        self.config = config
        self._script = await run_sync(worker_source)
        limits = config.limits
        root = await run_sync(partial(source_root, config.workspace))
        info = await self.command(
            ["info", "--format", "{{json .}}"], timeout_seconds=config.startup_timeout_seconds
        )
        self.check(info, "inspect engine")
        try:
            _EngineInfo.model_validate_json(info.stdout)
        except ValidationError as error:
            raise SandboxError(
                "Docker requires Linux and CPU, memory, swap and PID limits"
            ) from error
        image = await self.command(
            ["image", "inspect", "--format", "{{json .Config.Volumes}}", self.image],
            timeout_seconds=config.startup_timeout_seconds,
        )
        self.check(image, "inspect pre-pulled image")
        if json.loads(image.stdout):
            raise SandboxError("Sandbox images must not declare automatically mounted volumes")
        argv = [
            "create",
            "--name",
            self.name,
            "--pull",
            "never",
            "--read-only",
            "--no-healthcheck",
            "--init",
            "--user",
            "65532:65532",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--network",
            "none" if config.network is NetworkAccess.NONE else "bridge",
            "--cpus",
            str(limits.cpus),
            "--memory",
            f"{limits.memory_mb}m",
            "--memory-swap",
            f"{limits.memory_mb}m",
            "--pids-limit",
            str(limits.max_processes),
            "--log-driver",
            "none",
            "--workdir",
            "/workspace",
            "--tmpfs",
            f"/tmp:rw,exec,nosuid,nodev,size={limits.tmp_mb}m,mode=1777",
        ]
        seed: bytes | None = None
        if config.workspace.mode is WorkspaceMode.COPY:
            seed = await run_sync(
                partial(
                    seed_archive,
                    config.workspace,
                    min(limits.max_transfer_bytes, limits.workspace_mb * BYTES_PER_MIB),
                )
            )
            argv.extend(
                [
                    "--tmpfs",
                    f"/workspace:rw,exec,nosuid,nodev,size={limits.workspace_mb}m,"
                    "uid=65532,gid=65532,mode=0700",
                ]
            )
        else:
            if any(c in str(root) for c in (",", "\n", "\0")):
                raise ConfigError("Docker mount source contains unsupported separators")
            mount = f"type=bind,source={root},target=/workspace,bind-recursive=disabled"
            if config.workspace.readonly:
                mount += ",readonly"
            argv.extend(["--mount", mount])
        for key, value in environment(config.env).items():
            argv.extend(["--env", f"{key}={value}"])
        if self.runtime is not None:
            argv.extend(["--runtime", self.runtime])
        argv.extend(
            [
                "--entrypoint",
                self.python,
                self.image,
                "-I",
                "-c",
                "import time; time.sleep(2147483647)",
            ]
        )
        self._attempted = True
        created = await self.command(argv, timeout_seconds=config.startup_timeout_seconds)
        self.check(created, "create")
        started = await self.command(
            ["start", self.name], timeout_seconds=config.startup_timeout_seconds
        )
        self.check(started, "start")
        await client.initialize(seed)
        self._mark_ready()

    @staticmethod
    def check(output: ProcessOutput, operation: str) -> None:
        if output.returncode:
            detail = output.stderr.decode("utf-8", errors="replace")[:2000]
            raise SandboxError(f"Docker could not {operation}: {detail}")

    async def aclose(self) -> None:
        self._state = RuntimeState.CLOSED
        if not self._attempted or self._removed:
            return
        output = await self.command(["rm", "--force", "--volumes", self.name])
        if output.returncode and b"No such container" not in output.stderr:
            self.check(output, "remove sandbox")
        self._removed = True

    async def exchange(
        self, request: Request, *, timeout_seconds: float, max_output_bytes: int
    ) -> ProcessOutput:
        async with self._gate.shared(request) as turn:
            return await self.execute(
                turn, timeout_seconds=timeout_seconds, max_output_bytes=max_output_bytes
            )

    async def execute(
        self, request: Request, *, timeout_seconds: float, max_output_bytes: int
    ) -> ProcessOutput:
        if self._state not in (RuntimeState.STARTING, RuntimeState.READY):
            raise SandboxError(f"Docker sandbox is not available: {self._state}")
        assert self._script is not None
        try:
            output = await run_process(
                [self.executable, "exec", "-i", self.name, self.python, "-I", "-c", self._script],
                input=encode(request),
                timeout_seconds=timeout_seconds,
                max_output_bytes=max_output_bytes,
            )
            self.check(output, "execute worker request")
            return output
        except OSError as error:
            await finish(self.aclose())
            raise SandboxError("Docker worker connection was lost") from error
        except BaseException:
            await finish(self.aclose())
            raise

    def _create_client(self, config: SandboxConfig) -> DockerClient:
        environment = "DockerBackend" if type(self) is DockerRuntime else type(self).__name__
        return DockerClient(self, config, gate=self._gate, environment=environment)


class DockerSandbox(Sandbox):
    def __init__(
        self,
        *,
        image: str,
        workspace: Workspace | None = None,
        network: NetworkAccess = NetworkAccess.NONE,
        env: Mapping[str, str] = {},
        limits: SandboxLimits | None = None,
        max_output_bytes: int = 1_048_576,
        startup_timeout_seconds: float = 60.0,
        commands: DockerCommands = DockerCommands(),
    ) -> None:
        super().__init__(
            backend=partial(DockerRuntime, image=image, commands=commands),
            workspace=workspace,
            network=network,
            env=env,
            limits=limits,
            max_output_bytes=max_output_bytes,
            startup_timeout_seconds=startup_timeout_seconds,
        )


__all__ = [
    "DockerCommands",
    "DockerSandbox",
]
