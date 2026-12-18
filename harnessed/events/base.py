from typing import Annotated

from pydantic import Field

from harnessed.kernel import Emit


class SessionEvent(Emit):
    @property
    def type(self) -> str:
        return type(self).__name__


class RecordedEvent(SessionEvent):
    pass


type Identifier = Annotated[str, Field(min_length=1)]


type StepNumber = Annotated[int, Field(ge=1)]


class TransientEvent[T](SessionEvent):
    pass
