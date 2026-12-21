import logging
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace

from harnessed.errors import ExtraNotInstalled
from harnessed.hooks import PriceUsage
from harnessed.kernel import Next, hook
from harnessed.models import ModelInfo, ModelUsage
from harnessed.plugin import Plugin

logger = logging.getLogger(__name__)

try:
    import genai_prices
except ModuleNotFoundError as error:
    if error.name is None or error.name.partition(".")[0] != "genai_prices":
        raise
    _HAS_GENAI_PRICES = False
else:
    _HAS_GENAI_PRICES = True


class Pricing(Plugin):
    def __init__(self) -> None:
        _require_genai_prices()
        super().__init__()

    @hook(PriceUsage)
    async def price(self, event: PriceUsage, next_: Next[ModelUsage]) -> ModelUsage:
        usage = await next_()
        if usage.cost is not None or event.model is None:
            return usage
        cost = _cost(usage, event.model)
        if cost is None:
            return usage
        return replace(usage, cost=cost)


@contextmanager
def live_prices() -> Generator[None]:
    _require_genai_prices()
    with genai_prices.UpdatePrices():
        yield


__all__ = ["Pricing", "live_prices"]


def _require_genai_prices() -> None:
    if not _HAS_GENAI_PRICES:
        raise ExtraNotInstalled("Install the pricing extra with: uv add 'harnessed[pricing]'")


def _cost(usage: ModelUsage, model: ModelInfo) -> float | None:
    try:
        price = genai_prices.calc_price(usage, model.name, provider_id=model.provider)
    except (LookupError, ValueError) as error:
        logger.debug("No price for model %r: %s", model.name, error)
        return None
    return float(price.total_price)
