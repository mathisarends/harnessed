import json
from collections.abc import Callable, Iterable, Iterator
from threading import Lock

from pydantic import TypeAdapter

from harnessed.errors import DeclarationError

_JSON_ADAPTER = TypeAdapter(object)


def write_rows(rows: Iterable[object], append: Callable[[bytes], None]) -> None:
    for row in rows:
        append(json_bytes(row) + b"\n")


def json_bytes(value: object) -> bytes:
    data = _JSON_ADAPTER.dump_python(value, mode="json", warnings="error")
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


class ReplayIterator:
    def __init__(self, rows: Iterator[object]) -> None:
        self._rows: Iterator[object] | None = rows
        self._data: bytes | None = None
        self._lock = Lock()

    def __call__(self, append: Callable[[bytes], None]) -> None:
        with self._lock:
            if self._data is None:
                self._capture(append)
                return
            data = self._data
        append(data)

    def _capture(self, append: Callable[[bytes], None]) -> None:
        rows = self._rows
        if rows is None:
            raise DeclarationError("Interrupted JsonLines iterator. Supply a fresh rows callback")
        self._rows = None
        buffer = bytearray()

        def capture(chunk: bytes) -> None:
            append(chunk)
            buffer.extend(chunk)

        write_rows(rows, capture)
        self._data = bytes(buffer)
