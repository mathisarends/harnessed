from collections.abc import Mapping
from functools import partial
from pathlib import Path

from harnessed.backends.bubblewrap import BubblewrapCommands, BubblewrapRuntime
from harnessed.sandbox import NetworkAccess, SandboxLimits, Workspace

from .sandbox import Sandbox

_DEFAULT_COMMANDS = BubblewrapCommands()


class BubblewrapSandbox(Sandbox):
    def __init__(
        self,
        *,
        rootfs: str | Path,
        workspace: Workspace | None = None,
        network: NetworkAccess = NetworkAccess.NONE,
        env: Mapping[str, str] = {},
        limits: SandboxLimits | None = None,
        max_output_bytes: int = 1_048_576,
        startup_timeout_seconds: float = 60.0,
        commands: BubblewrapCommands = _DEFAULT_COMMANDS,
    ) -> None:
        super().__init__(
            backend=partial(BubblewrapRuntime, rootfs=rootfs, commands=commands),
            workspace=workspace,
            network=network,
            env=env,
            limits=limits,
            max_output_bytes=max_output_bytes,
            startup_timeout_seconds=startup_timeout_seconds,
        )
