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
        """Report evaluation progress using the same field as training."""
        await ctx.emit(ProgressEvent(percent=50.0))
        return "Done"


async def test_plugin_patterns_and_hooks_distinguish_same_named_events() -> None:
    observed: list[TrainingProgressEvent] = []

    class Observer(Plugin):
        @hook(Training.ProgressEvent)
        def progress(self, event: Training.ProgressEvent) -> None:
            observed.append(event)

    assert Training.ProgressEvent is TrainingProgressEvent
    assert Training.EpochCompletedEvent is EpochCompletedEvent
    assert Evaluation.ProgressEvent is ProgressEvent
    model = ScriptedModel([call(Training.train), call(Evaluation.evaluate), "done"])
    agent = Agent(model=model, plugins=[Training(), Observer()])
    output: list[tuple[str, float | str]] = []
    streamed: list[TrainingProgressEvent] = []
    async with agent.session() as session:
        async with session.mount(Evaluation()), session.stream("Train and evaluate") as run:
            async for event in run:
                match event:
                    case Training.ProgressEvent(percent=percent):
                        output.append(("train", percent))
                        streamed.append(event)
                    case Training.EpochCompletedEvent(epoch=epoch):
                        output.append(("epoch", epoch))
                    case Evaluation.ProgressEvent(percent=percent):
                        output.append(("evaluate", percent))
                    case TurnResultEvent(result=result):
                        output.append(("result", result.text))
        assert session.log.registry.kind("evaluation.progress") is Evaluation.ProgressEvent
    assert observed == [TrainingProgressEvent(50.0)]
    assert observed[0] is streamed[0]
    assert output == [("train", 50.0), ("epoch", 1), ("evaluate", 50.0), ("result", "done")]


def test_sdk_plugins_expose_the_canonical_event_classes() -> None:
    assert Rules.RuleTriggeredEvent is RuleTriggeredEvent
    assert Rules.events == Rules.emits == (RuleTriggeredEvent,)
    assert ToolOutputPreview.SpillCreatedEvent is SpillCreatedEvent
    assert ToolOutputPreview.SpillExpiredEvent is SpillExpiredEvent
    assert LatestObservationOnly.ObservationPolicyAppliedEvent is ObservationPolicyAppliedEvent


async def test_subclasses_keep_inherited_event_registrations() -> None:
    class ExtendedEvaluation(Evaluation):
        emits = (EpochCompletedEvent,)

    assert ExtendedEvaluation.emits == (ProgressEvent, EpochCompletedEvent)
    assert Evaluation.emits == (ProgressEvent,)
    agent = Agent(model=ScriptedModel([]), plugins=[ExtendedEvaluation()])
    async with agent.session() as session:
        await session.emit(ExtendedEvaluation.ProgressEvent(10.0))
        await session.emit(ExtendedEvaluation.EpochCompletedEvent(1))


async def test_legacy_event_declarations_still_register() -> None:
    class Legacy(Plugin):
        events = (ProgressEvent,)

    async with Agent(model=ScriptedModel([]), plugins=[Legacy()]).session() as session:
        assert session.log.registry.kind("evaluation.progress") is ProgressEvent

    with pytest.raises(TypeError, match="both emits and events"):

        class MixedChild(Legacy):
            emits = (EpochCompletedEvent,)


def test_two_inheritance_paths_share_one_event_class() -> None:
    class Left(Evaluation):
        emits = (EpochCompletedEvent,)

    class Right(Evaluation):
        pass

    class Combined(Left, Right):
        pass

    assert Combined.emits == (ProgressEvent, EpochCompletedEvent)
    assert Combined.ProgressEvent is ProgressEvent


def test_declarations_cannot_overwrite_other_plugin_members() -> None:
    with pytest.raises(TypeError, match=r"Conflicting\.ProgressEvent"):

        class Conflicting(Plugin):
            ProgressEvent = None
            emits = (TrainingProgressEvent,)

    with pytest.raises(TypeError, match=r"Shadowing\.ProgressEvent"):

        class Shadowing(Training):
            ProgressEvent = None


def test_rejects_duplicate_event_names_and_mixed_declarations() -> None:
    with pytest.raises(TypeError, match=r"Duplicate event name.*ProgressEvent"):

        class Ambiguous(Plugin):
            emits = (TrainingProgressEvent, ProgressEvent)

    with pytest.raises(TypeError, match="both emits and events"):

        class Mixed(Plugin):
            events = (EpochCompletedEvent,)
            emits = (ProgressEvent,)


@pytest.mark.parametrize(
    "invalid", [ProgressEvent, [ProgressEvent], (object,), (ProgressEvent(1),)]
)
def test_emits_requires_a_tuple_of_event_classes(invalid: object) -> None:
    with pytest.raises(TypeError, match=r"Invalid\.emits"):

        class Invalid(Plugin):
            emits = invalid
