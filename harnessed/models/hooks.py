from dataclasses import dataclass

from harnessed.kernel import Waterfall

from .model import ModelInfo, ModelUsage, UsagePurpose


@dataclass(frozen=True, slots=True)
class PriceUsage(Waterfall[ModelUsage]):
    usage: ModelUsage
    model: ModelInfo | None
    purpose: UsagePurpose = UsagePurpose.RESPONSE
