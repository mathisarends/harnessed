from base64 import b64encode
from dataclasses import dataclass, field
from functools import partial
from hashlib import sha256
from importlib.resources import files
from inspect import getfile
from pathlib import Path, PurePosixPath
from typing import Annotated, ClassVar, Self
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import Field, TypeAdapter

from harnessed.errors import ConfigError
from harnessed.kernel import run_sync
from harnessed.plugin import Plugin
from harnessed.tools import ToolError

from .packages import InstallCommand

_COMMAND_ADAPTER = TypeAdapter(
    Annotated[str, Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.+-]*$", max_length=128)]
)
_DIGEST_ADAPTER = TypeAdapter(Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")])
_CHUNK_BYTES = 16 * 1024
_MAX_BUNDLE_BYTES = 16 * 1024 * 1024
_WHICH = """\
import shutil, sys
if shutil.which(sys.argv[1]) is None:
    raise SystemExit(f"The sandbox must have {sys.argv[1]} on PATH.")
"""


@dataclass(frozen=True, slots=True)
class RequiredCommand:
    name: str
    manager: ClassVar[str] = "require"
    version: ClassVar[None] = None

    def __post_init__(self) -> None:
        _COMMAND_ADAPTER.validate_python(self.name)

    async def ensure(self, run: InstallCommand) -> None:
        await run(["python3", "-I", "-c", _WHICH, self.name])


@dataclass(frozen=True, slots=True)
class Binary:
    name: str
    version: str
    source: str | bytes = field(repr=False)

    @property
    def manager(self) -> str:
        return "binary" if isinstance(self.source, str) else "bundled"

    @classmethod
    def download(cls, url: str, digest: str, name: str | None) -> Self:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username is not None:
            raise ConfigError("Use an HTTPS binary URL without credentials")
        filename = PurePosixPath(parts.path).name if name is None else name
        return cls(
            _COMMAND_ADAPTER.validate_python(filename),
            _DIGEST_ADAPTER.validate_python(digest.lower()),
            url,
        )

    async def ensure(self, run: InstallCommand) -> None:
        resource = files(__package__).joinpath("install_binary.py")
        script = await run_sync(partial(resource.read_text, encoding="utf-8"))
        args = ["python3", "-I", "-c", script, self.name, self.version, uuid4().hex]
        if isinstance(self.source, str):
            await run([*args, self.source])
            return
        total = len(self.source)
        for offset in range(0, total, _CHUNK_BYTES):
            chunk = b64encode(self.source[offset : offset + _CHUNK_BYTES]).decode("ascii")
            status = "more" if offset + _CHUNK_BYTES < total else "last"
            result = await run([*args, str(offset), status, chunk])
            if result.strip() == "ready":
                break


@dataclass(frozen=True, slots=True)
class BundleSource:
    path: Path
    name: str
    manager: ClassVar[str] = "bundled"
    version: ClassVar[None] = None

    def __post_init__(self) -> None:
        _COMMAND_ADAPTER.validate_python(self.name)
        if ".." in self.path.parts or (self.path.anchor and not self.path.is_absolute()):
            raise ConfigError("Use a plugin-relative path without traversal or an absolute path")

    def snapshot(self, plugin: type[Plugin] | None) -> Binary:
        path = self.path
        if not path.is_absolute():
            if plugin is None:
                raise ConfigError("Use an absolute bundled file path in the application allowlist")
            root = Path(getfile(plugin)).resolve().parent
            path = (root / path).resolve()
            if not path.is_relative_to(root):
                raise ConfigError("Bundled file must stay inside the plugin directory")
        if not path.is_file():
            raise ToolError(f"Missing bundled file: {self.path}")
        with path.open("rb") as source:
            data = source.read(_MAX_BUNDLE_BYTES + 1)
        if not data or len(data) > _MAX_BUNDLE_BYTES:
            raise ToolError("A bundled executable must be nonempty and at most 16 MiB")
        return Binary(self.name, sha256(data).hexdigest(), data)
