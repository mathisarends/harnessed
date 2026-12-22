from typing import ClassVar

from pydantic import BaseModel

from harnessed.events import CompactionAppliedEvent
from harnessed.models import Model, ModelRequest
from harnessed.plugin import Plugin


class ContextStrategy[ConfigT: BaseModel](Plugin[ConfigT], slot="context", provides=True):
    keeps_history: ClassVar[bool] = False

    async def prepare(
        self,
        request: ModelRequest,
        *,
        model: Model,  # noqa: ARG002 -- part of the contract; a strategy sizes the request for it
    ) -> ModelRequest:
        return request

    async def recover(
        self,
        request: ModelRequest,  # noqa: ARG002 -- part of the contract; the rejected request
        *,
        model: Model,  # noqa: ARG002 -- part of the contract; the model that rejected it
    ) -> bool:
        return False

    async def compact(
        self,
        request: ModelRequest,  # noqa: ARG002 -- part of the contract; the next request
        *,
        model: Model,  # noqa: ARG002 -- part of the contract; the session's model
    ) -> CompactionAppliedEvent | None:
        return None
