import asyncio
import threading
from collections.abc import Iterator
from contextlib import contextmanager


@contextmanager
def release_on_exit(*gates: asyncio.Event | threading.Event) -> Iterator[None]:
    try:
        yield
    finally:
        for gate in gates:
            gate.set()
