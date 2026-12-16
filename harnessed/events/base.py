from typing import Annotated

from pydantic import Field

from harnessed.kernel import Emit


class SessionEvent(Emit):
    @property
    def type(self) -> str:
        return type(self).__name__


class RecordedEvent(SessionEvent):
    """An event recorded in the session log during execution.

    A configured store receives it in ``commit.events`` and decides what to keep.
    Reopening a session restores state without replaying recorded events.
    """


type Identifier = Annotated[str, Field(min_length=1)]


type StepNumber = Annotated[int, Field(ge=1)]


class TransientEvent[T](SessionEvent):
    """A live notification, never persisted; T preserves a stream's result type.

    Ordinary notifications need no type argument. Terminal result notifications
    bind T so narrowing an open stream retains the application's output type.
    """
