import asyncio
import inspect
from collections.abc import Awaitable, Callable
from typing import Any

type Disposer = Callable[[], Awaitable[None]]


async def resolve[T](value: T | Awaitable[T]) -> T:
    return await value if inspect.isawaitable(value) else value


async def run_sync[T](
    callback: Callable[[], T], *, on_cancel: Callable[[], None] | None = None
) -> T:
    worker = asyncio.create_task(asyncio.to_thread(callback))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        try:
            if on_cancel is not None:
                on_cancel()
        finally:
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    continue
                except BaseException:  # noqa: BLE001 -- The caller's cancellation is raised below.
                    break
            if not worker.cancelled():
                worker.exception()
        raise


def effect(cleanup: Callable[[], Any]) -> Disposer:
    active = True

    async def dispose() -> None:
        nonlocal active
        if active:
            active = False
            await resolve(cleanup())

    return dispose
