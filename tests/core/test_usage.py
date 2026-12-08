from dataclasses import replace

import pytest

from harnessed import Agent, Plugin, hook
from harnessed.events import ModelUsageRecordedEvent, TurnEndedEvent
from harnessed.events.codec import builtin_codec
from harnessed.hooks import Next, PriceUsage
from harnessed.models import ModelChunk, ModelInfo, ModelUsage
from harnessed.models.model import sum_usage
from harnessed.testing import ScriptedModel, reply
from tests._audit import Audit, AuditProjection


def test_cache_hit_rate_and_optional_totals_use_canonical_counters():
    usage = ModelUsage(100, 10, cache_read_tokens=80, cache_write_tokens=5, reasoning_tokens=4)
    assert usage.cache_hit_rate == 0.8
    assert (
        builtin_codec().decode(builtin_codec().encode(ModelUsageRecordedEvent(usage))).usage
        == usage
    )
    combined = sum_usage([usage, ModelUsage(20, 2)])
    assert combined.total_tokens == 132 and combined.cache_read_tokens is None


async def test_final_usage_is_recorded_once_and_session_totals_survive_replay():
    partial, final = ModelUsage(10, 2), ModelUsage(10, 5, cache_read_tokens=8, cost=0.01)
    model = ScriptedModel(
        [
            [ModelChunk(text="first", usage=partial), ModelChunk(usage=final)],
            [ModelChunk(text="second", usage=ModelUsage(20, 3))],
        ]
    )
    async with Agent(model=model).session() as session:
        session_audit = Audit(session)
        first = await session.run("Go")
        assert first.usage == final
        await session.run("Again")
        ends = [event for event in session_audit.events if isinstance(event, TurnEndedEvent)]
        assert [event.usage for event in ends] == [final, ModelUsage(20, 3)]
        assert builtin_codec().decode(builtin_codec().encode(ends[0])).usage == final
        recorded = [
            event for event in session_audit.events if isinstance(event, ModelUsageRecordedEvent)
        ]
        assert len(recorded) == 2
        assert session.usage.input_tokens == 30 and session.usage.output_tokens == 8
        assert AuditProjection(session_audit.events).usage == session.usage


def test_one_hour_cache_writes_are_part_of_cache_writes_and_add_up():
    usage = ModelUsage(100, 5, cache_write_tokens=40, cache_write_1h_tokens=30)
    combined = sum_usage([usage, ModelUsage(10, 1, cache_write_tokens=8, cache_write_1h_tokens=0)])
    assert (combined.cache_write_tokens, combined.cache_write_1h_tokens) == (48, 30)
    assert sum_usage([usage, ModelUsage(10, 1)]).cache_write_1h_tokens is None
    with pytest.raises(ValueError, match="part of cache_write_tokens"):
        ModelUsage(100, cache_write_tokens=10, cache_write_1h_tokens=11)
    with pytest.raises(ValueError, match="part of cache_write_tokens"):
        ModelUsage(100, cache_write_1h_tokens=1)


def test_usage_events_recorded_before_model_attribution_still_decode():
    codec = builtin_codec()
    stored = codec.encode(ModelUsageRecordedEvent(ModelUsage(10, 2, cost=0.5)))
    del stored["data"]["model"]
    del stored["data"]["usage"]["cache_write_1h_tokens"]
    event = codec.decode(stored)
    assert isinstance(event, ModelUsageRecordedEvent)
    assert event.model is None and event.usage == ModelUsage(10, 2, cost=0.5)


class FlatRate(Plugin):
    """Price the house model at one cent per request, as an application price source would."""

    @hook(PriceUsage)
    async def price(self, event: PriceUsage, next_: Next[ModelUsage]) -> ModelUsage:
        usage = await next_()
        if event.model is None or event.model.name != "house-model":
            return usage
        return replace(usage, cost=0.01)


async def test_usage_is_priced_by_hooks_and_recorded_with_its_model():
    info = ModelInfo("house-model", provider="house")
    model = ScriptedModel([reply("first", usage=ModelUsage(10, 2))], info=info)
    async with Agent(model=model, plugins=[FlatRate()]).session() as session:
        session_audit = Audit(session)
        result = await session.run("Go")
    [recorded] = [e for e in session_audit.events if isinstance(e, ModelUsageRecordedEvent)]
    assert recorded.model == info
    assert recorded.usage.cost == result.usage.cost == session.usage.cost == 0.01
