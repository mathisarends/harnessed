from dataclasses import dataclass
from enum import StrEnum
from typing import TypedDict

PROTOCOL_VERSION = 2


class Operation(StrEnum):
    RUN = "run"
    READ = "read"
    WRITE = "write"
    LIST = "list"
    GLOB = "glob"
    GREP = "grep"
    STAT = "stat"
    EXISTS = "exists"
    DELETE = "delete"
    REPLACE = "replace"
    READ_BYTES = "read_bytes"
    IMPORT = "import"
    SNAPSHOT = "snapshot"


@dataclass(frozen=True, slots=True)
class Request:
    operation: Operation
    version: int = PROTOCOL_VERSION
    path: str = "."
    text: str = ""
    old: str = ""
    new: str = ""
    offset: int = 0
    limit: int | None = None
    argv: tuple[str, ...] = ()
    timeout_seconds: float = 30.0
    max_output_bytes: int = 1_048_576
    max_transfer_bytes: int = 16_777_216


class RequestDocument(TypedDict):
    operation: Operation
    version: int
    path: str
    text: str
    old: str
    new: str
    offset: int
    limit: int | None
    argv: tuple[str, ...]
    timeout_seconds: float
    max_output_bytes: int
    max_transfer_bytes: int


@dataclass(frozen=True, slots=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
