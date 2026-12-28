import asyncio
import json
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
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
    WorkspaceSnapshot,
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
from harnessed.integrations.sandbox.types import environment
from harnessed.integrations.sandbox.workspace import seed_archive, source_root
from harnessed.kernel import run_sync

from .instance import DockerSandboxInstance
from .lease import exclusive_worker
from .lifecycle import LABEL, ContainerInfo, DockerSandboxRef, fingerprint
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
        await self._launch(config, managed=False)

    async def provision(
        self, config: SandboxConfig, snapshot: WorkspaceSnapshot | None
    ) -> DockerSandboxRef:
        ref = await self._initialize_managed(config, snapshot)
        self._state = RuntimeState.CLOSED
        self._attempted = False
        return ref

    @asynccontextmanager
    async def temporary(self, config: SandboxConfig) -> AsyncGenerator[DockerSandboxInstance]:
        ref = await self._initialize_managed(config, None)
        try:
            async with self.connect(ref, config) as sandbox:
                yield sandbox
        finally:
            await finish(self.aclose())

    @asynccontextmanager
    async def connect(
        self, ref: DockerSandboxRef, config: SandboxConfig
    ) -> AsyncGenerator[DockerSandboxInstance]:
        info = await self._inspect(ref.container_id)
        if info is None:
            raise SandboxError("Docker sandbox no longer exists")
        info.verify(ref, self._fingerprint(config))
        async with exclusive_worker(
            self.executable, ref.container_id, self.python, config=config
        ) as lease:
            current = await self._inspect(ref.container_id)
            if current is None or current.ref != ref:
                raise SandboxError("Docker sandbox changed during attach")
            yield DockerSandboxInstance(ref, lease)

    async def remove(self, ref: DockerSandboxRef, config: SandboxConfig) -> None:
        info = await self._inspect(ref.container_id)
        if info is None:
            return
        if info.container_id != ref.container_id:
            raise SandboxError("Docker sandbox identity does not match")
        if not info.state.running:
            await self._remove_container(ref.container_id)
            return
        info.verify(ref, self._fingerprint(config))
        async with exclusive_worker(self.executable, ref.container_id, self.python, config=config):
            await self._remove_container(ref.container_id)

    @staticmethod
    def check(output: ProcessOutput, operation: str) -> None:
        if output.returncode:
            detail = output.stderr.decode("utf-8", errors="replace")[:2000]
            raise SandboxError(f"Docker could not {operation}: {detail}")

    async def aclose(self) -> None:
        self._state = RuntimeState.CLOSED
        if not self._attempted or self._removed:
            return
        await self._remove_container(self.name)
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

    async def _inspect(self, identifier: str) -> ContainerInfo | None:
        output = await self.command(["container", "inspect", "--format", "{{json .}}", identifier])
        if output.returncode and b"No such container" in output.stderr:
            return None
        self.check(output, "inspect sandbox")
        return ContainerInfo.parse(output)

    async def _initialize_managed(
        self, config: SandboxConfig, snapshot: WorkspaceSnapshot | None
    ) -> DockerSandboxRef:
        try:
            async with asyncio.timeout(config.startup_timeout_seconds):
                await self._launch(config, managed=True, snapshot=snapshot)
                info = await self._inspect(self.name)
                if info is None:
                    raise SandboxError("New Docker sandbox disappeared")
                ref = info.ref
                info.verify(ref, self._fingerprint(config))
                self.name = ref.container_id
                return ref
        except BaseException:
            await finish(self.aclose())
            raise

    async def _remove_container(self, identifier: str) -> None:
        output = await self.command(["rm", "--force", "--volumes", identifier])
        if output.returncode and b"No such container" not in output.stderr:
            self.check(output, "remove sandbox")

    def _fingerprint(self, config: SandboxConfig) -> str:
        return fingerprint(config, self.image, self.python, runtime=self.runtime)

    async def _launch(
        self, config: SandboxConfig, *, managed: bool, snapshot: WorkspaceSnapshot | None = None
    ) -> None:
        client = self._begin_start(config)
        self.config = config
        self._script = await run_sync(worker_source)
        await self._check_engine(config)
        argv = self._create_args(config)
        if managed:
            argv.extend(["--label", f"{LABEL}={self._fingerprint(config)}"])
        seed = await self._workspace(argv, config, snapshot)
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

    async def _check_engine(self, config: SandboxConfig) -> None:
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

    def _create_args(self, config: SandboxConfig) -> list[str]:
        limits = config.limits
        return [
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

    async def _workspace(
        self, argv: list[str], config: SandboxConfig, snapshot: WorkspaceSnapshot | None
    ) -> bytes | None:
        limits = config.limits
        if config.workspace.mode is not WorkspaceMode.MOUNT:
            argv.extend(
                [
                    "--tmpfs",
                    f"/workspace:rw,exec,nosuid,nodev,size={limits.workspace_mb}m,"
                    "uid=65532,gid=65532,mode=0700",
                ]
            )
            if snapshot is not None:
                return snapshot.data
            if config.workspace.mode is WorkspaceMode.COPY:
                return await run_sync(partial(seed_archive, config.workspace, limits.archive_bytes))
            return None
        root = await run_sync(partial(source_root, config.workspace))
        if any(c in str(root) for c in (",", "\n", "\0")):
            raise ConfigError("Docker mount source contains unsupported separators")
        mount = f"type=bind,source={root},target=/workspace,bind-recursive=disabled"
        if config.workspace.readonly:
            mount += ",readonly"
        argv.extend(["--mount", mount])
        return None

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
        self._runtime_factory = partial(DockerRuntime, image=image, commands=commands)
        super().__init__(
            backend=self._runtime_factory,
            workspace=workspace,
            network=network,
            env=env,
            limits=limits,
            max_output_bytes=max_output_bytes,
            startup_timeout_seconds=startup_timeout_seconds,
        )

    @asynccontextmanager
    async def temporary(self) -> AsyncGenerator[DockerSandboxInstance]:
        backend = self._runtime_factory()
        async with backend.temporary(self._managed_config()) as sandbox:
            yield sandbox

    async def create(self) -> DockerSandboxRef:
        backend = self._runtime_factory()
        return await backend.provision(self._managed_config(), None)

    @asynccontextmanager
    async def connect(self, ref: DockerSandboxRef) -> AsyncGenerator[DockerSandboxInstance]:
        backend = self._runtime_factory()
        async with backend.connect(ref, self._managed_config()) as sandbox:
            yield sandbox

    async def restore(self, snapshot: WorkspaceSnapshot) -> DockerSandboxRef:
        if self._managed_config().workspace.mode is WorkspaceMode.MOUNT:
            raise SandboxError("Cannot restore into a mounted host directory")
        if len(snapshot.data) > self.config.limits.archive_bytes:
            raise SandboxError("Workspace snapshot exceeds byte limit")
        backend = self._runtime_factory()
        return await backend.provision(self._managed_config(), snapshot)

    async def remove(self, ref: DockerSandboxRef) -> None:
        backend = self._runtime_factory()
        await backend.remove(ref, self._managed_config())

    def _managed_config(self) -> SandboxConfig:
        workspace = self.config.workspace
        return self.config_for(workspace if workspace is not None else Workspace.empty())


__all__ = [
    "DockerCommands",
    "DockerSandbox",
    "DockerSandboxInstance",
    "DockerSandboxRef",
]
