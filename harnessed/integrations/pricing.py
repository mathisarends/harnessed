"""Price model usage with genai-prices; install it with the ``pricing`` extra.

PydanticAI models already report costs from genai-prices. ``Pricing`` fills the
cost of usage that has none, and ``live_prices()`` keeps the price data current.
"""

import logging
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace

from harnessed.kernel import Next, hook
from harnessed.models import ModelInfo, ModelUsage
from harnessed.runtime.hooks import PriceUsage
from harnessed.runtime.plugin import Plugin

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
    """Set the cost of usage that has none from the current genai-prices data.

    A cost the model reports, or that another ``PriceUsage`` hook sets, stays
    unchanged. Usage of a model that genai-prices does not know keeps
    ``cost=None`` and is logged at debug level; pricing never fails a request.
    The cost is fixed when the usage is recorded.
    """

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
    """Refresh genai-prices data hourly in a background thread while open.

    Enter it once for the lifetime of an application. Fetches never block a
    request, and a failed fetch keeps the last prices. Nested and concurrent uses
    share one thread. Costs that PydanticAI models report use the same data.
    """
    _require_genai_prices()
    with genai_prices.UpdatePrices():
        yield


def _require_genai_prices() -> None:
    if not _HAS_GENAI_PRICES:
        raise ImportError("Install the pricing extra with: uv add 'harnessed[pricing]'")


def _cost(usage: ModelUsage, model: ModelInfo) -> float | None:
    try:
        price = genai_prices.calc_price(usage, model.name, provider_id=model.provider)
    except (LookupError, ValueError) as error:
        # Unknown models and usage that genai-prices cannot price are expected.
        logger.debug("No price for model %r: %s", model.name, error)
        return None
    return float(price.total_price)


__all__ = ["Pricing", "live_prices"]
