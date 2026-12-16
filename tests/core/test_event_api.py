from dataclasses import FrozenInstanceError
from enum import StrEnum
from importlib import import_module
from typing import Annotated, Literal, get_args, get_type_hints

import pytest
from pydantic import Field, TypeAdapter, ValidationError

from harnessed import Agent, Approvals, Decision, Plugin, events, hook, tool
from harnessed import event as declare_event
from harnessed.events import (
    LogEvent,
    Message,
    RecordedEvent,
    SessionEvent,
    Tool,
    TransientEvent,
    Turn,
    stream,
)
from harnessed.events.registry import EventRegistry
from harnessed.events.stream import StreamEvent, TurnResultEvent
from harnessed.models import ModelChunk, ToolCall
from harnessed.models.values import to_dict
from harnessed.testing import ScriptedModel
from tests._audit import Audit, roundtrip
from tests._events import builtin_event_types, default_tag, tag_from_class_name

type Notification = Annotated[
    events.Text.DeltaEvent | events.Reasoning.DeltaEvent | events.Approval.NeededEvent,
    Field(discriminator="type"),
]


@pytest.mark.parametrize("event_type", builtin_event_types())
def test_event_tag_matches_class_name(event_type: type) -> None:
    assert default_tag(event_type) == tag_from_class_name(event_type.__name__)


@pytest.mark.parametrize("event_type", builtin_event_types())
def test_builtin_event_bases_match_log_membership(event_type: type) -> None:
    recorded = event_type in get_args(get_args(LogEvent.__value__)[0])
    assert issubclass(event_type, SessionEvent)
    assert issubclass(event_type, RecordedEvent) is recorded
    assert issubclass(event_type, TransientEvent) is not recorded


def test_each_builtin_has_one_public_namespace_and_no_flat_export() -> None:
    assert stream.TurnResultEvent is TurnResultEvent
    expected = set(builtin_event_types()) - {TurnResultEvent}
    exported = []
    for name in events.__all__:
        namespace = getattr(events, name)
        if not isinstance(namespace, type):
            continue
        for member, kind in vars(namespace).items():
            if member.endswith("Event"):
                assert not hasattr(events, kind.__name__)
                exported.append(kind)
    assert set(exported) == expected
    assert len(exported) == len(expected)


def test_registry_recognizes_every_builtin_stream_and_log_event():
    registry = EventRegistry()
    kinds = builtin_event_types()
    assert kinds
    for kind in kinds:
        assert registry.kind(default_tag(kind)) is kind


class TrainingTag(StrEnum):
    SCORE = "training.score"
    FINISHED = "training.finished"
    INVALID = "training..empty"


@declare_event(TrainingTag.SCORE)
class ScoreEvent(TransientEvent):
    score: float


@declare_event(TrainingTag.FINISHED)
class FinishedEvent(RecordedEvent):
    epochs: int


def test_decorator_creates_frozen_discriminated_records() -> None:
    registry = EventRegistry((ScoreEvent, FinishedEvent))
    assert get_type_hints(ScoreEvent)["type"] == Literal[TrainingTag.SCORE]
    score = ScoreEvent(score=0.5)
    assert score.type is TrainingTag.SCORE
    with pytest.raises(FrozenInstanceError):
        score.score = 0.1
    registry.validate(score)
    adapter = TypeAdapter(Annotated[ScoreEvent | FinishedEvent, Field(discriminator="type")])
    assert adapter.validate_json(adapter.dump_json(score)) == score
    record = FinishedEvent(epochs=3)
    assert to_dict(record)["type"] == "training.finished"
    assert roundtrip(record) == record
    with pytest.raises(ValidationError):
        ScoreEvent(score=1.0, type=TrainingTag.FINISHED)
    with pytest.raises(ValidationError):
        ScoreEvent(score="0.5")


def test_decorator_rejects_malformed_or_ambiguous_declarations() -> None:
    with pytest.raises(TypeError, match="StrEnum"):
        declare_event("training.score")
    with pytest.raises(ValueError, match="dot-separated"):
        declare_event(TrainingTag.INVALID)
    with pytest.raises(TypeError, match="derive"):
        declare_event(TrainingTag.SCORE)(object)
    with pytest.raises(TypeError, match="discriminator"):

        @declare_event(TrainingTag.SCORE)
        class AmbiguousEvent(TransientEvent):
            type: str


@pytest.mark.parametrize(
    "namespace",
    [
        "approval",
        "context",
        "message",
        "reasoning",
        "rule",
        "spill",
        "step",
        "text",
        "tool",
    ],
)
def test_short_name_event_namespaces_are_removed(namespace):
    assert not hasattr(events, namespace)
    with pytest.raises(ModuleNotFoundError):
        import_module(f"harnessed.events.{namespace}")


async def test_direct_public_event_imports_observe_the_canonical_runtime_events():
    observed: list[RecordedEvent] = []

    class Observer(Plugin):
        @tool(readonly=True)
        async def echo(self, value: str) -> str:
            return value

        @hook(Message.AssistantEvent)
        async def on_assistant(self, event: Message.AssistantEvent) -> None:
            observed.append(event)

        @hook(Tool.ExecutionFinishedEvent)
        async def on_tool_finished(self, event: Tool.ExecutionFinishedEvent) -> None:
            observed.append(event)

        @hook(Turn.EndedEvent)
        async def on_turn(self, event: Turn.EndedEvent) -> None:
            observed.append(event)

    agent = Agent(
        model=ScriptedModel([[ModelChunk(tool_call=ToolCall("echo", {"value": "hello"}))], "done"]),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Observer()],
    )
    async with agent.session() as session:
        session_audit = Audit(session)
        await session.run("Say hello")
        assert [type(event) for event in observed] == [
            Message.AssistantEvent,
            Tool.ExecutionFinishedEvent,
            Message.AssistantEvent,
            Turn.EndedEvent,
        ]
        assert all(any(event is record for record in session_audit.events) for event in observed)


def test_data_notifications_roundtrip_through_a_discriminated_union():
    adapter = TypeAdapter(Notification)
    notifications = [
        events.Text.DeltaEvent("message", "hello"),
        events.Reasoning.DeltaEvent("message", "thinking"),
        events.Approval.NeededEvent("request", ToolCall("publish"), "Publish?"),
    ]
    assert set(adapter.json_schema()["discriminator"]["mapping"]) == {
        "text.delta",
        "reasoning.delta",
        "approval.needed",
    }
    for notification in notifications:
        assert adapter.validate_json(adapter.dump_json(notification)) == notification


def test_namespaced_log_events_use_canonical_tags_only():
    record = to_dict(events.Turn.StartedEvent("turn"))
    assert record["type"] == "turn.started"
    with pytest.raises(ValidationError):
        TypeAdapter(events.LogEvent).validate_python({**record, "type": "TurnStartedEvent"})
    assert events.Compaction.AppliedEvent.type == "compaction.applied"
    assert events.Spill.CreatedEvent.type == "spill.created"


def test_live_notifications_cannot_spoof_a_different_registered_discriminator():
    with pytest.raises(ValidationError):
        events.Text.DeltaEvent("message", "hello", type="reasoning.delta")


def test_compaction_lifecycle_roundtrips_as_live_events():
    adapter = TypeAdapter(StreamEvent[None])
    for event in (
        events.Compaction.StartedEvent("compact", before_tokens=100),
        events.Compaction.FinishedEvent(
            "compact", events.CompactionOutcome.CANCELLED, before_tokens=100
        ),
    ):
        assert adapter.validate_json(adapter.dump_json(event)) == event
        assert isinstance(event, events.TransientEvent)
