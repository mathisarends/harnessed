from dataclasses import dataclass
from itertools import product
from time import time_ns
from typing import Annotated, NamedTuple, Protocol

from pydantic import AfterValidator, Field, NonNegativeInt, StringConstraints, TypeAdapter
from pydantic.dataclasses import dataclass as value_dataclass

from harnessed.models.values import VALUE_CONFIG

_DEVICE_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"{prefix}{index}" for prefix, index in product(("COM", "LPT"), range(1, 10))}
)


def _portable_key(key: str) -> str:
    parts = key.split("/")
    if any(part.endswith(".") or part.split(".")[0].upper() in _DEVICE_NAMES for part in parts):
        raise ValueError("Session file keys must be portable relative names")
    return key


type FileKey = Annotated[
    str,
    StringConstraints(
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*(/[a-zA-Z0-9][a-zA-Z0-9_.-]*)*$", max_length=240
    ),
    AfterValidator(_portable_key),
]
type FileOffset = Annotated[int, Field(ge=0)]
type ReadLimit = Annotated[int, Field(ge=1, le=16_000)]
_KEY = TypeAdapter(FileKey, config=VALUE_CONFIG)
_RANGE = TypeAdapter(tuple[FileOffset, ReadLimit], config=VALUE_CONFIG)


class _FileRange(NamedTuple):
    offset: int
    limit: int


def _validate_file_key(key: str) -> str:
    return _KEY.validate_python(key)


def _validate_file_range(offset: int, limit: int) -> _FileRange:
    return _FileRange(*_RANGE.validate_python((offset, limit)))


@dataclass(frozen=True, slots=True)
class StoredFile:
    key: str
    size_bytes: int
    modified_ns: int


@value_dataclass(frozen=True, config=VALUE_CONFIG)
class TextValue:
    key: FileKey
    text: str
    modified_ns: NonNegativeInt


class SessionFiles(Protocol):
    """A session namespace; keys never refer to files belonging to another session."""

    async def put(self, key: str, text: str) -> None:
        """Create or replace text under a key in this session's namespace."""
        ...

    async def read(self, key: str, *, offset: int = 0, limit: int = 4000) -> str:
        """Read a character range; offset and limit count characters, not bytes."""
        ...

    async def remove(self, key: str) -> None:
        """Remove a text resource from this session's namespace."""
        ...

    async def entries(self) -> tuple[StoredFile, ...]:
        """List stored resource metadata without loading their contents."""
        ...


class MemoryFiles:
    """Text resources owned by one live conversation."""

    def __init__(self, values: tuple[TextValue, ...] = ()) -> None:
        self._values: dict[str, tuple[str, int]] = {
            value.key: (value.text, value.modified_ns) for value in values
        }

    def snapshot(self, keys: set[str] | None = None) -> tuple[TextValue, ...]:
        keys = set(self._values) if keys is None else keys
        return tuple(
            TextValue(key, *self._values[key]) for key in sorted(keys) if key in self._values
        )

    def retain(self, keys: set[str]) -> None:
        self._values = {key: value for key, value in self._values.items() if key in keys}

    async def put(self, key: str, text: str) -> None:
        key = _validate_file_key(key)
        if not isinstance(text, str):
            raise TypeError("Session file content must be text")
        self._values[key] = text, time_ns()

    async def read(self, key: str, *, offset: int = 0, limit: int = 4000) -> str:
        key = _validate_file_key(key)
        offset, limit = _validate_file_range(offset, limit)
        try:
            return self._values[key][0][offset : offset + limit]
        except KeyError:
            raise FileNotFoundError(key) from None

    async def remove(self, key: str) -> None:
        self._values.pop(_validate_file_key(key), None)

    def clear(self) -> None:
        """Release the live session's text resources."""
        self._values.clear()

    async def entries(self) -> tuple[StoredFile, ...]:
        return tuple(
            StoredFile(key, len(text.encode("utf-8")), modified)
            for key, (text, modified) in sorted(self._values.items())
        )
