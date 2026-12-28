from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Self

from pydantic import BaseModel, Field, ValidationError

from harnessed.errors import ConfigError
from harnessed.integrations.sandbox import SandboxConfig, SandboxError, WorkspaceMode
from harnessed.integrations.sandbox.transport import ProcessOutput

LABEL = "io.harnessed.sandbox.config"


@dataclass(frozen=True, slots=True)
class DockerSandboxRef:
    id: str

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-f0-9]{64}\.[a-f0-9]{32}", self.id):
            raise ConfigError("Invalid Docker sandbox reference")

    @property
    def container_id(self) -> str:
        return self.id.split(".", 1)[0]


class ContainerInfo(BaseModel):
    container_id: str = Field(alias="Id", pattern=r"^[a-f0-9]{64}$")
    state: _ContainerState = Field(alias="State")
    config: _ContainerConfig = Field(alias="Config")

    @property
    def ref(self) -> DockerSandboxRef:
        stamp = hashlib.sha256(self.state.started_at.encode()).hexdigest()[:32]
        return DockerSandboxRef(f"{self.container_id}.{stamp}")

    @classmethod
    def parse(cls, output: ProcessOutput) -> Self:
        try:
            info = cls.model_validate_json(output.stdout)
        except ValidationError:
            raise SandboxError("Invalid Docker container metadata") from None
        if LABEL not in info.config.labels:
            raise SandboxError("Container is not a managed Harnessed sandbox")
        return info

    def verify(self, ref: DockerSandboxRef, fingerprint: str) -> None:
        if self.ref != ref or not self.state.running:
            raise SandboxError("Docker sandbox stopped or restarted and lost its workspace")
        if self.config.labels[LABEL] != fingerprint:
            raise SandboxError("Docker sandbox configuration does not match")


def fingerprint(config: SandboxConfig, image: str, python: str, *, runtime: str | None) -> str:
    settings = config.model_dump(mode="json", exclude={"workspace", "startup_timeout_seconds"})
    if config.workspace.mode is WorkspaceMode.MOUNT:
        settings["mount"] = config.workspace.model_dump(mode="json")
    settings.update(image=image, python=python, runtime=runtime)
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()


class _ContainerConfig(BaseModel):
    labels: dict[str, str] = Field(alias="Labels")


class _ContainerState(BaseModel):
    running: bool = Field(alias="Running")
    started_at: str = Field(alias="StartedAt")
