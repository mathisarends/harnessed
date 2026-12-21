import asyncio
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import asynccontextmanager

from harnessed.errors import DeclarationError, RunUnavailable, SessionClosed, SessionStateError
from harnessed.events import ControlState, SessionControlChangedEvent
from harnessed.events import SessionStatus as SessionStatus

from .hooks import SessionAborting
from .log import SessionLog


class StopAtBoundary(Exception):
    pass


_TRANSITIONS = {
    SessionStatus.IDLE: {SessionStatus.RUNNING, SessionStatus.PAUSED, SessionStatus.STOPPING},
    SessionStatus.RUNNING: {SessionStatus.IDLE, SessionStatus.PAUSED, SessionStatus.STOPPING},
    SessionStatus.PAUSED: {SessionStatus.IDLE, SessionStatus.RUNNING, SessionStatus.STOPPING},
    SessionStatus.STOPPING: {SessionStatus.IDLE},
    SessionStatus.CLOSED: set(),
}


class SessionControl:
    def __init__(
        self,
        log: SessionLog,
        drive: Callable[[], Coroutine[None, None, None]],
        inside_driver: Callable[[], bool],
    ) -> None:
        self.log = log
        self._turn_time = log.turn_time
        self._drive = drive
        self._inside_driver = inside_driver
        self.status = SessionStatus.IDLE
        self.task: asyncio.Task[None] | None = None
        self.error: Exception | None = None
        self.ready = False
        self._finishing = False
        self.closing = False
        self.suspending = False
        self._changed = asyncio.Event()
        self._request_lock = asyncio.Lock()
        self._maintenance = asyncio.Lock()
        self._maintenance_owner: asyncio.Task | None = None
        self._request_owner: asyncio.Task | None = None
        self.synchronize()

    async def pause(self) -> None:
        self._check_external()
        async with self._request():
            self.check_open()
            if self.log.control.state in (ControlState.STOPPING, ControlState.ABORTING):
                return
            if not self.log.control.paused:
                running = self.task is not None and not self.task.done() and not self._finishing
                await self.log.append(
                    SessionControlChangedEvent(
                        ControlState.PAUSING if running else ControlState.PAUSED
                    )
                )
        while self.log.control.state == ControlState.PAUSING:
            if self.error is not None:
                raise self.error
            await self._changed.wait()
            self.check_open()
        await self.log.flush()

    async def resume(self) -> None:
        self.check_open()
        async with self._request():
            self.check_open()
            if self.log.control.state in (ControlState.STOPPING, ControlState.ABORTING):
                return
            if self.log.control.state != ControlState.ACTIVE:
                await self.log.append(SessionControlChangedEvent(ControlState.ACTIVE))
        self.wake()

    async def wait_until_idle(self) -> None:
        self._check_external()
        while True:
            self.check_open()
            if self.error is not None:
                raise self.error
            if self.status is SessionStatus.IDLE and not self.log.inbox.pending:
                return
            await self._changed.wait()

    def check_open(self) -> None:
        if self.closing or self.status is SessionStatus.CLOSED:
            raise SessionClosed("This session is closed")

    def fail(self, error: Exception) -> None:
        self.error = error
        self.ready = False
        if self.task is not None and not self.task.done():
            self.task.cancel()
        self.notify()

    def start(self) -> None:
        self.ready = True
        self.wake()

    async def cancel_turn(self, turn_id: str) -> None:
        await self._terminate(immediate=True, keep_inbox=True, turn_id=turn_id)
        self.wake()

    def wake(self) -> None:
        if not self.ready or self.closing or self.log.control.state != ControlState.ACTIVE:
            return
        if not (self.log.has_wakeup or self.log.open_turn is not None):
            return
        if self.task is not None and not self.task.done():
            if self._finishing:
                self.task.add_done_callback(lambda _: self.wake())
            return
        self.error = None
        self._finishing = False
        self.task = asyncio.create_task(self._drive(), name=f"harnessed:{self.log.id}")
        self.task.add_done_callback(lambda _: self.notify())
        self.synchronize()

    async def finish_driver(self) -> None:
        self._finishing = True
        if self.log.control.stopped:
            await self.finish_termination()
        if self.log.control.state == ControlState.PAUSING:
            await self.log.append(SessionControlChangedEvent(ControlState.PAUSED))
        self.synchronize()

    def synchronize(self) -> None:
        state = self.log.control.state
        if self.status is SessionStatus.CLOSED:
            return
        if state in (ControlState.STOPPING, ControlState.ABORTING, ControlState.STOPPED):
            target = SessionStatus.STOPPING
        elif state == ControlState.PAUSED:
            target = SessionStatus.PAUSED
        elif self.task is not None and not self.task.done() and not self._finishing:
            target = SessionStatus.RUNNING
        else:
            target = SessionStatus.IDLE
        if target != self.status:
            if target not in _TRANSITIONS[self.status]:
                raise SessionStateError(f"Invalid session transition: {self.status} -> {target}")
            self.status = target
        self.notify()

    async def finish_failure(self, error: Exception) -> None:
        self.error = error
        await self.finish_termination(discard_inbox=not self.log.persistence_failed)

    async def finish_termination(self, *, discard_inbox: bool = False) -> None:
        self._finishing = True
        if self.log.control.state not in (ControlState.STOPPING, ControlState.STOPPED):
            await self._abort_owned_work()
        await self.log.repair_interrupted(children=False, discard_inbox=discard_inbox)
        self.notify()

    async def close(self, *, preserve_paused: bool = False) -> None:
        if self.status is SessionStatus.CLOSED:
            return
        self._check_external()
        async with self._request():
            self.closing = True
            self.suspending = preserve_paused and self.log.control.paused
        if self.ready and not self.suspending and not self.log.persistence_failed:
            await self._terminate(immediate=True, keep_inbox=False, during_close=True)
        if self.task is not None and not self.task.done():
            self.task.cancel()
            try:
                await asyncio.shield(self.task)
            except asyncio.CancelledError:
                if not self.task.cancelled():
                    raise
        self.status = SessionStatus.CLOSED
        self.notify()

    def notify(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    async def _terminate(
        self,
        *,
        immediate: bool,
        keep_inbox: bool,
        during_close: bool = False,
        turn_id: str | None = None,
    ) -> None:
        if not during_close:
            self._check_external()
        if type(keep_inbox) is not bool:
            raise DeclarationError("keep_inbox must be a bool")
        async with self._request():
            if not during_close:
                self.check_open()
            if turn_id is not None and not self._turn_is_open(turn_id):
                return
            if immediate and turn_id is None:
                await self._abort_owned_work()
            task = self._running_task()
            if task is None and self.log.open_turn is None and not self.log.inbox.pending:
                if self.log.control.state != ControlState.ACTIVE:
                    await self.log.append(SessionControlChangedEvent(ControlState.ACTIVE))
                return
            entered = await self._enter_termination(
                task, immediate=immediate, keep_inbox=keep_inbox, turn_id=turn_id
            )
            if not entered:
                return
            if task is None:
                await self.finish_termination()
        if task is not None:
            await self._join_terminated(task)
        self.synchronize()

    def _check_external(self) -> None:
        self.check_open()
        if self._inside_driver():
            raise SessionStateError(
                "A driver hook or tool cannot wait for its own control boundary"
            )

    @asynccontextmanager
    async def _request(self) -> AsyncGenerator[None]:
        task = asyncio.current_task()
        if self._request_owner is task:
            yield
            return
        async with self._request_lock:
            self._request_owner = task
            try:
                yield
            finally:
                self._request_owner = None

    @asynccontextmanager
    async def maintenance(self) -> AsyncGenerator[None]:
        self._check_external()
        task = asyncio.current_task()
        if self._maintenance_owner is task:
            raise SessionStateError(
                "A maintenance hook cannot reserve its own boundary recursively"
            )
        async with self._request(), self._maintenance:
            self.check_open()
            if self.status not in (SessionStatus.IDLE, SessionStatus.PAUSED):
                raise SessionStateError(
                    "Pause the session before changing a running turn's history"
                )
            self._maintenance_owner = task
            try:
                yield
            finally:
                self._maintenance_owner = None

    async def checkpoint(self) -> None:
        while True:
            async with self._maintenance:
                state = self.log.control.state
            if state == ControlState.ACTIVE:
                return
            if state == ControlState.PAUSING:
                await self.log.append(SessionControlChangedEvent(ControlState.PAUSED))
            elif state == ControlState.STOPPING:
                raise StopAtBoundary
            elif state in (ControlState.ABORTING, ControlState.STOPPED):
                raise asyncio.CancelledError
            else:
                with self._turn_time.paused():
                    await self._changed.wait()

    async def stop(self, *, keep_inbox: bool = False) -> None:
        await self._terminate(immediate=False, keep_inbox=keep_inbox)

    async def abort(self, *, keep_inbox: bool = False) -> None:
        await self._terminate(immediate=True, keep_inbox=keep_inbox)

    async def join(self) -> None:
        self._check_external()
        while self.task is not None and not self.task.done():
            await asyncio.shield(self.task)
        if self.error is not None:
            raise self.error

    def _turn_is_open(self, turn_id: str) -> bool:
        turn = self.log.open_turn
        return turn is not None and turn.id == turn_id

    def _running_task(self) -> asyncio.Task[None] | None:
        task = self.task
        if task is not None and (task.done() or self._finishing):
            return None
        return task

    async def _enter_termination(
        self,
        task: asyncio.Task[None] | None,
        *,
        immediate: bool,
        keep_inbox: bool,
        turn_id: str | None,
    ) -> bool:
        state = self.log.control.state
        requested = ControlState.ABORTING if immediate else ControlState.STOPPING
        if state in (requested, ControlState.ABORTING):
            return True
        try:
            await self.log.append(
                SessionControlChangedEvent(requested, keep_inbox), expected_turn=turn_id
            )
            if immediate and turn_id is not None:
                await self._abort_owned_work()
        except RunUnavailable:
            return False
        finally:
            if (
                immediate
                and task is not None
                and self.log.control.state == ControlState.ABORTING
                and not task.cancelling()
            ):
                task.cancel()
        return True

    async def _join_terminated(self, task: asyncio.Task[None]) -> None:
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():
                raise
            await self.finish_termination()

    async def _abort_owned_work(self) -> None:
        scope = self.log.scope
        if scope is not None:
            await scope.dispatch(SessionAborting(self.log))
