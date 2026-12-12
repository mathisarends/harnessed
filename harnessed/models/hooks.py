from dataclasses import dataclass

from harnessed.kernel import Waterfall

from .model import ModelInfo, ModelUsage, UsagePurpose


@dataclass(frozen=True)
class PriceUsage(Waterfall[ModelUsage]):
    """Set the cost of one model request before its usage is recorded.

    Return the usage from next_(), or a copy with a ``cost``. The recorded cost
    stays fixed; later price changes do not reprice it. Dispatched for agent-loop
    and compaction requests, including partial usage of interrupted requests.
    ``model`` is ``None`` when a custom summarizer does not report its model.
    """

    usage: ModelUsage
    model: ModelInfo | None
    purpose: UsagePurpose = UsagePurpose.RESPONSE
