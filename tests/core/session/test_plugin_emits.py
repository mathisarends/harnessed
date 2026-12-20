from dataclasses import dataclass, field
from typing import Literal

import pytest

from examples.plugin_authoring.training import Training
from examples.plugin_authoring.training.events import EpochCompletedEvent
from examples.plugin_authoring.training.events import ProgressEvent as TrainingProgressEvent
from harnessed import Agent, Inject, Plugin, ToolContext, hook, tool
from harnessed.events import (
    ObservationPolicyAppliedEvent,
    SpillCreatedEvent,
    SpillExpiredEvent,
    TransientEvent,
)
from harnessed.events.stream import TurnResultEvent
from harnessed.plugins import LatestObservationOnly, Rules, ToolOutputPreview
from harnessed.plugins.rules import RuleTriggeredEvent
from harnessed.testing import ScriptedModel, call


@dataclass(frozen=True, slots=True)
class ProgressEvent(TransientEvent):
    percent: float
    type: Literal["evaluation.progress"] = field(default="evaluation.progress", kw_only=True)


class Evaluation(Plugin):
    emits = (ProgressEvent,)

    @tool(readonly=True)
    async def evaluate(self, *, ctx: Inject[ToolContext]) -> str:
        await ctx.emit(ProgressEvent(percent=50.0))
        return "Done"


async def test_patterns_and_hooks_distinguish_same_named_event_classes() -> None:
    observed: list[TrainingProgressEvent] = []

    class Observer(Plugin):
        @hook(TrainingProgressEvent)
        def progress(self, event: TrainingProgressEvent) -> None:
            observed.append(event)

    model = ScriptedModel([call(Training.train), call(Evaluation.evaluate), "done"])
    agent = Agent(model=model, plugins=[Training(), Observer()])
    output: list[tuple[str, float | str]] = []
    streamed: list[TrainingProgressEvent] = []
    async with agent.session() as session:
        async with session.mount(Evaluation()), session.stream("Train and evaluate") as run:
            async for event in run:
                match event:
                    case TrainingProgressEvent(percent=percent):
                        output.append(("train", percent))
                        streamed.append(event)
                    case EpochCompletedEvent(epoch=epoch):
                        output.append(("epoch", epoch))
                    case ProgressEvent(percent=percent):
                        output.append(("evaluate", percent))
                    case TurnResultEvent(result=result):
                        output.append(("result", result.text))
        assert session.log.registry.kind("evaluation.progress") is None
    assert observed == [TrainingProgressEvent(50.0)]
    assert observed[0] is streamed[0]
    assert output == [("train", 50.0), ("epoch", 1), ("evaluate", 50.0), ("result", "done")]


def test_sdk_plugins_declare_their_event_classes() -> None:
    assert Rules.emits == (RuleTriggeredEvent,)
    assert ToolOutputPreview.emits == (SpillCreatedEvent, SpillExpiredEvent)
    assert LatestObservationOnly.emits == (ObservationPolicyAppliedEvent,)


async def test_subclasses_keep_inherited_event_registrations() -> None:
    class ExtendedEvaluation(Evaluation):
        emits = (EpochCompletedEvent,)

    assert ExtendedEvaluation.emits == (ProgressEvent, EpochCompletedEvent)
    assert Evaluation.emits == (ProgressEvent,)
    agent = Agent(model=ScriptedModel([]), plugins=[ExtendedEvaluation()])
    async with agent.session() as session:
        await session.emit(ProgressEvent(10.0))
        await session.emit(EpochCompletedEvent(1))


async def test_only_emits_registers_event_classes() -> None:
    class Unregistered(Plugin):
        events = (ProgressEvent,)

    async with Agent(model=ScriptedModel([]), plugins=[Unregistered()]).session() as session:
        assert session.log.registry.kind("evaluation.progress") is None


def test_each_event_class_is_declared_once() -> None:
    class Left(Evaluation):
        emits = (EpochCompletedEvent,)

    class Right(Evaluation):
        emits = (ProgressEvent,)

    class Combined(Left, Right):
        pass

    assert Right.emits == (ProgressEvent,)
    assert Combined.emits == (ProgressEvent, EpochCompletedEvent)


async def test_one_plugin_emits_same_named_classes_with_distinct_tags() -> None:
    class Both(Plugin):
        emits = (TrainingProgressEvent, ProgressEvent)

    async with Agent(model=ScriptedModel([]), plugins=[Both()]).session() as session:
        assert session.log.registry.kind("training.progress") is TrainingProgressEvent
        assert session.log.registry.kind("evaluation.progress") is ProgressEvent


@pytest.mark.parametrize(
    "invalid",
    [
        ProgressEvent,
        pytest.param([ProgressEvent], id="list"),
        pytest.param((object,), id="not-an-event-class"),
        pytest.param((ProgressEvent(1),), id="event-instance"),
    ],
)
def test_emits_requires_a_tuple_of_event_classes(invalid: object) -> None:
    with pytest.raises(TypeError, match=r"Invalid\.emits"):

        class Invalid(Plugin):
            emits = invalid
