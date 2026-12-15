import asyncio

from harnessed.sessions import SessionCommit
from tests._commits import CommitRecorder

WAIT_SECONDS = 5


class ProcessDied(Exception):
    """Stop the session at the first commit the dying process could not write."""


class CrashingStore(CommitRecorder):
    """A store whose process dies: nothing written afterwards survives.

    ``writes`` kills the process at a commit, so it also starts no further tool.
    """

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


async def finish(session) -> None:
    await session.resume()
    await asyncio.wait_for(session.wait_until_idle(), WAIT_SECONDS)
