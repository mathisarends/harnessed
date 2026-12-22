import asyncio

from harnessed import Session
from harnessed.sessions import SessionCommit
from tests._commits import CommitRecorder

WAIT_SECONDS = 5


class ProcessDied(Exception):
    pass


class CrashingStore(CommitRecorder):
    def __init__(self, *, writes: int | None = None) -> None:
        super().__init__(documents=True)
        self.alive = True
        self.died = asyncio.Event()
        self.left = writes

    async def write(self, commit: SessionCommit) -> None:
        if self.left == 0:
            self.alive = False
            raise ProcessDied
        if not self.alive:
            return
        if self.left is not None:
            self.left -= 1
        await super().write(commit)

    def die(self) -> None:
        self.alive = False
        self.died.set()

    def restart(self) -> None:
        self.alive = True
        self.left = None


async def finish(session: Session) -> None:
    await session.resume()
    await asyncio.wait_for(session.wait_until_idle(), WAIT_SECONDS)
