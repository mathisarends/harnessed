from pydantic import BaseModel

from harnessed.events import CompactionAppliedEvent
from harnessed.models import Model, ModelRequest
from harnessed.plugin import Plugin


class ContextStrategy[ConfigT: BaseModel](Plugin[ConfigT], slot="context", provides=True):
    """Keep model requests within the context window; fills the ``context`` slot.

    The session asks the strategy in its scope at each of the three points
    below, so a strategy mounted later answers from then on. Without one,
    requests are sent as they are and nothing is compacted. Every operation
    defaults to doing nothing. The built-in strategies are ``Context`` for
    conversation history and ``CurrentState`` for a fresh view each step.
    """

    async def prepare(
        self,
        request: ModelRequest,
        *,
        model: Model,  # noqa: ARG002 -- part of the contract; a strategy sizes the request for it
    ) -> ModelRequest:
        """Return the request to send for a step, reduced when it would be too long."""
        return request

    async def recover(
        self,
        request: ModelRequest,  # noqa: ARG002 -- part of the contract; the rejected request
        *,
        model: Model,  # noqa: ARG002 -- part of the contract; the model that rejected it
    ) -> bool:
        """Reduce the history after the provider rejected ``request`` as too long.

        ``True`` retries the turn with one new step; ``False`` fails it with the
        provider's error.
        """
        return False

    async def compact(
        self,
        request: ModelRequest,  # noqa: ARG002 -- part of the contract; the next request
        *,
        model: Model,  # noqa: ARG002 -- part of the contract; the session's model
    ) -> CompactionAppliedEvent | None:
        """Reduce the history for ``session.compact()`` and return its record, if any."""
        return None
