import threading
from collections.abc import Iterator
from decimal import Decimal

import pytest

pytest.importorskip("genai_prices")

import genai_prices
from genai_prices import data_snapshot, types

from harnessed import Agent, Compaction, Context
from harnessed.context import every_turns
from harnessed.events import ModelUsageRecordedEvent, UsagePurpose
from harnessed.integrations.pricing import Pricing, live_prices
from harnessed.models import ModelInfo, ModelUsage
from harnessed.testing import ScriptedModel, reply
from tests._audit import Audit

HOUSE = ModelInfo("house-model", provider="house", context_window=128_000)
UPDATE_TIMEOUT_SECONDS = 5.0
UPDATER_THREAD = "genai_prices:update"


def house_prices(*, input_mtok: str = "2") -> data_snapshot.DataSnapshot:
    """Offline prices for one model: per million input, output and cache-write tokens."""
    prices = types.ModelPrice(
        input_mtok=Decimal(input_mtok),
        output_mtok=Decimal(10),
        cache_write_mtok=Decimal(3),
        cache_write_1h_mtok=Decimal(4),
    )
    model = types.ModelInfo(
        id="house-model", match=types.ClauseEquals("house-model"), prices=prices
    )
    provider = types.Provider(id="house", name="House", api_pattern="house", models=[model])
    return data_snapshot.DataSnapshot([provider], from_auto_update=False)


@pytest.fixture(autouse=True)
def snapshot() -> Iterator[None]:
    data_snapshot.set_custom_snapshot(house_prices())
    yield
    data_snapshot.set_custom_snapshot(None)


def updater() -> threading.Thread | None:
    return next((t for t in threading.enumerate() if t.name == UPDATER_THREAD), None)


async def recorded_costs(info: ModelInfo, *usages: ModelUsage) -> list[float | None]:
    model = ScriptedModel([reply("answer", usage=usage) for usage in usages], info=info)
    async with Agent(model=model, plugins=[Pricing()]).session() as session:
        session_audit = Audit(session)
        for _ in usages:
            await session.run("Go")
    return [e.usage.cost for e in session_audit.events if isinstance(e, ModelUsageRecordedEvent)]


@pytest.mark.parametrize(
    ("info", "usage", "cost"),
    [
        (HOUSE, ModelUsage(1_000_000, 100_000), 3.0),
        (HOUSE, ModelUsage(1_000_000, cache_write_tokens=1_000_000), 3.0),
        (
            HOUSE,
            ModelUsage(1_000_000, cache_write_tokens=1_000_000, cache_write_1h_tokens=500_000),
            3.5,
        ),
        (HOUSE, ModelUsage(1_000_000, 100_000, cost=0.25), 0.25),
        (ModelInfo("mystery-model", provider="house"), ModelUsage(1_000_000), None),
    ],
    ids=["custom-model", "cache-writes", "one-hour-writes", "reported-cost", "unknown-model"],
)
async def test_pricing_fills_missing_costs_only(info, usage, cost):
    assert await recorded_costs(info, usage) == [cost]


async def test_recorded_costs_keep_the_price_they_were_recorded_at():
    model = ScriptedModel(
        [reply("first", usage=ModelUsage(1_000_000)), reply("second", usage=ModelUsage(1_000_000))],
        info=HOUSE,
    )
    async with Agent(model=model, plugins=[Pricing()]).session() as session:
        first = await session.run("Go")
        data_snapshot.set_custom_snapshot(house_prices(input_mtok="5"))
        second = await session.run("Again")
    assert (first.usage.cost, second.usage.cost, session.usage.cost) == (2.0, 5.0, 7.0)


async def test_compaction_usage_is_priced_with_the_summarizer_model():
    model = ScriptedModel(
        [
            reply("first", usage=ModelUsage(10)),
            "retained",
            reply("summary", usage=ModelUsage(1_000_000)),
            reply("next", usage=ModelUsage(10)),
        ],
        info=HOUSE,
    )
    compaction = Compaction(trigger=every_turns(1), keep_last_steps=1)
    async with Agent(
        model=model, context=Context(compaction=compaction), plugins=[Pricing()]
    ).session() as session:
        session_audit = Audit(session)
        for text in ("x" * 4000, "retained", "current"):
            await session.run(text)
    [summary] = [
        event
        for event in session_audit.events
        if isinstance(event, ModelUsageRecordedEvent) and event.purpose is UsagePurpose.COMPACTION
    ]
    assert (summary.model, summary.usage.cost) == (HOUSE, 2.0)


async def test_pricing_alone_starts_no_thread_and_fetches_nothing(monkeypatch):
    def fetch(_updater: genai_prices.UpdatePrices) -> data_snapshot.DataSnapshot:
        raise AssertionError("Pricing must not fetch prices")

    monkeypatch.setattr(genai_prices.UpdatePrices, "fetch", fetch)
    assert await recorded_costs(HOUSE, ModelUsage(1_000_000)) == [2.0]
    assert updater() is None


def test_live_prices_refreshes_in_the_background_while_open(monkeypatch):
    fetched = house_prices(input_mtok="5")
    monkeypatch.setattr(genai_prices.UpdatePrices, "fetch", lambda _updater: fetched)
    with live_prices():
        assert genai_prices.wait_prices_updated_sync(UPDATE_TIMEOUT_SECONDS)
        assert data_snapshot.get_snapshot() is fetched
        running = updater()
        assert running is not None
    running.join(UPDATE_TIMEOUT_SECONDS)
    assert not running.is_alive()
    assert data_snapshot.get_snapshot() is fetched
