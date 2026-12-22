import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import replace

import pytest

from harnessed import (
    Agent,
    ApprovalRules,
    Approvals,
    Compaction,
    Context,
    Plugin,
    SessionStatus,
    tool,
)
from harnessed.errors import SessionFormatError
from harnessed.events import StepOutcome, TurnEndedEvent
from harnessed.events.unions import SESSION_EVENT_TYPES
from harnessed.models import (
    AssistantMessage,
    ImageReference,
    ModelChunk,
    ModelRequest,
    ModelUsage,
    Role,
    SystemMessage,
    TextPart,
    ToolCall,
    ToolMessage,
    ToolStatus,
    UserMessage,
)
from harnessed.plugins import ToolOutputPreview
from harnessed.sessions import (
    HistoryEntry,
    HistoryStep,
    HistoryTurn,
    SessionCheckpoint,
    SessionCommit,
    SessionState,
    SessionStore,
    SessionValue,
    StoredMessage,
    StoredSession,
)
from harnessed.testing import CallbackModel, ExtractiveSummarizer, ScriptedModel, call, reply
from tests._commits import CommitRecorder
from tests._crashes import CrashingStore

_WAIT_SECONDS = 5
_IMAGE_BYTES = 64_000


class Desk(Plugin, provides=True):
    count = SessionValue(int, key="desk.count", default=0)

    @tool(readonly=True)
    async def read(self, page: int) -> str:
        return f"page {page} " * 60

    @tool
    async def note(self) -> str:
        await self.count.set(self.count.get() + 1)
        return "noted"


def _desk(model: ScriptedModel | CallbackModel, *, max_files: int = 128) -> Agent:
    compaction = Compaction(
        trigger=lambda _: False,
        keep_last_steps=1,
        summarizer=ExtractiveSummarizer(),
        max_summary_tokens=8,
    )
    return Agent(
        model=model,
        approvals=Approvals(rules=ApprovalRules(allow=[Desk.read, Desk.note])),
        context=Context(compaction=compaction),
        plugins=[
            Desk(),
            ToolOutputPreview(threshold_tokens=32, preview_tokens=4, max_files=max_files),
        ],
    )


class ObservedStore(CommitRecorder):
    def __init__(self) -> None:
        super().__init__()
        self.session = None
        self.moments: list[tuple[StoredSession, SessionState, tuple]] = []

    async def write(self, commit: SessionCommit) -> None:
        await super().write(commit)
        if self.session is not None:
            waiting = tuple(item.message for item in self.session.log.inbox.pending)
            stored = self.stored(commit.session_id)
            self.moments.append((stored, self.session.state(), waiting))


def _without_file_times(state: SessionState) -> SessionState:
    return replace(state, files=tuple(replace(file, modified_ns=0) for file in state.files))


async def test_every_commit_reopens_with_the_conversation_the_session_had():
    store = ObservedStore()
    model = ScriptedModel(
        [
            "A red square.",
            call("read", page=1),
            call("read", page=2),
            "Two pages.",
            call("note"),
            call("read", page=1),
            "Noted.",
            "Bye.",
        ]
    )
    agent = _desk(model, max_files=1)
    async with agent.session(id="desk", store=store) as session:
        store.session = session
        image = await session.assets.put(b"red square", media_type="image/png")
        await session.run(UserMessage((ImageReference(image),)))
        await session.run("Read")
        assert await session.compact() is not None
        await session.append_message(UserMessage("The desk is wooden."))
        await session.run("Note")
        await session.pause()
        await session.submit("Goodbye")
        await session.resume()
        await session.wait_until_idle()
    assert len(store.moments) > 30
    for stored, state, waiting in store.moments:
        reader = CommitRecorder()
        reader.put("desk", stored)
        async with _desk(ScriptedModel([]), max_files=1).session(
            id="desk", store=reader
        ) as reopened:
            assert _without_file_times(reopened.state()) == _without_file_times(state)
            assert tuple(item.message for item in reopened.log.inbox.pending) == waiting


async def test_a_commit_holds_each_message_and_image_once():
    store = CommitRecorder()
    async with Agent(model=ScriptedModel(["seen"] * 6)).session(store=store) as session:
        for index in range(6):
            image = await session.assets.put(bytes([index]) * _IMAGE_BYTES, media_type="image/png")
            await session.run(UserMessage((ImageReference(image),)))
    positions = [message.position for commit in store.commits for message in commit.messages]
    assert positions == list(range(12))
    stored = [asset for c in store.commits for m in c.messages for asset in m.assets]
    assert len(stored) == 6
    queued = [len(commit.checkpoint.assets) for commit in store.commits]
    assert set(queued) == {0, 1} and queued[-1] == 0


async def test_import_moves_boundaries_with_the_retained_messages():
    state = SessionState(
        history=(
            HistoryEntry(4, UserMessage("first"), "old"),
            HistoryEntry(8, AssistantMessage("answer"), "old"),
        ),
        turns=(HistoryTurn("old", 10),),
        steps=(HistoryStep("old", 0, 2), HistoryStep("old", 2, 9)),
    )
    store = CommitRecorder()
    agent = Agent(model=ScriptedModel(["second answer"]), instructions="Answer briefly.")
    async with agent.session(id="case", state=state, store=store) as session:
        await session.run("second")
        assert session.state().next_position == 4
    checkpoint = store.checkpoint("case")
    assert list(store.messages["case"]) == [0, 1, 2, 3]
    assert [turn.boundary for turn in checkpoint.turns] == [2, 4]
    assert [(step.start, step.boundary) for turn in checkpoint.turns for step in turn.steps] == [
        (0, 2),
        (2, 4),
    ]


async def test_the_checkpoint_does_not_repeat_the_conversation():
    store = CommitRecorder()
    text = "x" * 4_000
    async with Agent(model=ScriptedModel([text] * 10)).session(store=store) as session:
        for _ in range(10):
            await session.run(text)
        conversation = sum(len(entry.message.text) for entry in session.state().history)
    assert conversation == 80_000
    assert len(store.commits[-1].checkpoint.to_json()) < 2_000


async def test_unstored_images_of_queued_input_survive_a_crash():
    store = CrashingStore()
    agent = Agent(model=ScriptedModel(["seen"]))
    async with agent.session(id="queued", store=store) as session:
        await session.pause()
        image = await session.assets.put(b"pixels", media_type="image/png")
        await session.submit(UserMessage((ImageReference(image), TextPart("What is this?"))))
        store.die()
    store.restart()
    async with agent.session(id="queued", store=store) as session:
        assert await session.assets.read(image) == b"pixels"
        await session.resume()
        await asyncio.wait_for(session.wait_until_idle(), _WAIT_SECONDS)
        assert session.messages[-1].text == "seen"


async def _stored_after_a_crash_in_a_tool() -> CrashingStore:
    store, started = CrashingStore(), asyncio.Event()

    class Hang(Plugin):
        def __init__(self, started: asyncio.Event) -> None:
            super().__init__()
            self.started = started

        @tool
        async def send(self) -> str:
            self.started.set()
            await asyncio.Event().wait()
            return "sent"

    agent = Agent(
        model=ScriptedModel(["first", call("send")]),
        approvals=Approvals(rules=ApprovalRules(allow=[Hang.send])),
        plugins=[Hang(started)],
    )
    async with agent.session(id="case", store=store) as session:
        await session.run("Hello")
        await session.submit("Send it")
        await asyncio.wait_for(started.wait(), _WAIT_SECONDS)
        store.die()
    store.restart()
    return store


def _change(store: CommitRecorder, change) -> None:
    document = store.checkpoints["case"]
    assert isinstance(document, dict)
    store.checkpoints["case"] = change(document)


async def _continue(store: CommitRecorder) -> tuple[str, ...]:
    async with Agent(model=ScriptedModel(["next answer"])).session(
        id="case", store=store
    ) as session:
        if session.status is SessionStatus.PAUSED:
            await session.resume()
            await asyncio.wait_for(session.wait_until_idle(), _WAIT_SECONDS)
        else:
            await session.run("Next")
        calls = [
            c for m in session.messages if isinstance(m, AssistantMessage) for c in m.tool_calls
        ]
        (result,) = [m for m in session.messages if isinstance(m, ToolMessage)]
        assert [call.id for call in calls] == [result.tool_call_id]
        assert result.status is ToolStatus.UNKNOWN and "unknown" in result.text
        return tuple(message.text for message in session.messages if message.text)


async def test_documents_with_fields_from_another_version_open_normally():
    store = await _stored_after_a_crash_in_a_tool()
    for position, document in store.messages["case"].items():
        message = {**document["message"], "mood": "calm"}
        store.messages["case"][position] = {**document, "message": message, "added_later": 1}
    _change(store, lambda document: {**document, "added_later": {"nested": True}})
    _change(store, lambda d: {k: v for k, v in d.items() if k not in {"children", "keep_inbox"}})
    async with Agent(model=ScriptedModel(["done"])).session(id="case", store=store) as session:
        assert session.status is SessionStatus.PAUSED
        assert session.log.open_turn is not None
        assert session.messages[0].text == "Hello"


def _without_call_progress(document):
    turn = document["turn"]
    latest = {**turn["latest"], "calls": []}
    return {**document, "turn": {**turn, "latest": latest}}


_OPEN_CALL_TURN = {"turn": {"start": {"type": "turn.started"}, "latest": 7}}


@pytest.mark.parametrize(
    "damage",
    [
        pytest.param(lambda document: {**document, "turn": {"start": "?"}}, id="turn"),
        pytest.param(lambda document: {**document, **_OPEN_CALL_TURN}, id="open-call"),
        pytest.param(_without_call_progress, id="missing-progress"),
        pytest.param(lambda _: "{not json", id="text"),
        pytest.param(lambda _: "[]", id="list"),
    ],
)
async def test_an_unreadable_checkpoint_loses_the_turn_but_not_the_conversation(damage, caplog):
    store = await _stored_after_a_crash_in_a_tool()
    _change(store, damage)
    texts = await _continue(store)
    assert texts[:3] == ("Hello", "first", "Send it")
    assert texts[-2:] == ("Next", "next answer")
    assert "nreadable" in caplog.text
    caplog.clear()
    async with Agent(model=ScriptedModel(["again"])).session(id="case", store=store) as session:
        assert (await session.run("And now?")).text == "again"
    assert not caplog.records


async def test_other_readable_parts_of_a_damaged_checkpoint_are_kept():
    store = CommitRecorder(documents=True)
    agent = _desk(ScriptedModel([call("note"), "done"]))
    async with agent.session(id="case", store=store) as session:
        await session.run("Note")
    _change(store, lambda document: {**document, "approvals": "everything"})
    async with _desk(ScriptedModel([])).session(id="case", store=store) as session:
        assert session.scope[Desk].count.get() == 1


def _tags(value: object) -> set[str]:
    if isinstance(value, dict):
        own = {value["type"]} if isinstance(value.get("type"), str) else set()
        return own.union(*(_tags(item) for item in value.values()))
    if isinstance(value, list | tuple):
        return set().union(*(_tags(item) for item in value))
    return set()


async def test_the_checkpoint_stores_records_of_its_own_instead_of_events():
    store = CommitRecorder()
    model = ScriptedModel(["first"])
    async with Agent(model=model).session(id="case", store=store) as session:
        await session.run("Hello")
        await session.pause()
        await session.submit("Later")
    turns = [commit.checkpoint.turn for commit in store.commits]
    assert any(turn is not None for turn in turns)
    assert store.checkpoint("case").inbox
    stored = {tag for c in store.commits for tag in _tags(c.checkpoint.to_dict())}
    assert not stored & SESSION_EVENT_TYPES.keys()


async def test_queued_input_that_breaks_its_routing_rules_is_dropped_on_reading(caplog):
    store = CommitRecorder(documents=True)
    async with Agent(model=ScriptedModel([])).session(id="case", store=store) as session:
        await session.pause()
        await session.submit("Later")
    steer = {"mode": "steer", "limits": {"max_steps": 2}}
    _change(store, lambda d: {**d, "inbox": [{**d["inbox"][0], **steer}]})
    async with Agent(model=ScriptedModel([])).session(id="case", store=store) as session:
        assert session.log.inbox.pending == ()
    assert "inbox" in caplog.text


async def test_a_lost_message_is_reported_instead_of_continuing_with_a_gap():
    store = CommitRecorder()
    agent = _desk(ScriptedModel(["one", "two"]))
    async with agent.session(id="case", store=store) as session:
        await session.run("First " * 200)
        await session.run("Second")
        assert await session.compact() is not None
    retained = {**store.checkpoint("case").to_dict(), "retained": [0]}
    store.checkpoints["case"] = json.dumps(retained)
    del store.messages["case"][min(store.messages["case"])]
    with pytest.raises(SessionFormatError, match="lost messages"):
        async with agent.session(id="case", store=store):
            pytest.fail("A conversation with a gap must not open")


async def test_a_gap_in_the_uncompacted_messages_is_detected():
    store = CommitRecorder()
    async with Agent(model=ScriptedModel(["hi"])).session(id="case", store=store) as session:
        await session.run("hello")
    del store.messages["case"][0]
    with pytest.raises(SessionFormatError, match="lost messages"):
        store.stored("case").load("case")


async def test_a_store_must_return_the_session_it_was_asked_for():
    store = CommitRecorder()
    async with Agent(model=ScriptedModel(["hi"])).session(id="right", store=store) as session:
        await session.run("hello")

    class Mixed(SessionStore):
        async def read(self, session_id: str) -> StoredSession | None:
            return store.stored("right")

        async def write(self, commit: SessionCommit) -> None:
            pytest.fail("Nothing may be written to the wrong session")

    with pytest.raises(SessionFormatError, match="another session"):
        async with Agent(model=ScriptedModel([])).session(id="wrong", store=Mixed()):
            pytest.fail("The documents belong to another session")


async def test_a_session_stored_as_events_is_rejected_instead_of_opening_empty():
    store = CommitRecorder()
    store.messages["case"] = {}
    store.checkpoints["case"] = {"session_id": "case", "sequence": 4, "state": {}, "version": 3}
    with pytest.raises(SessionFormatError, match=r"Harnessed 0\.37 or earlier"):
        async with Agent(model=ScriptedModel([])).session(id="case", store=store):
            pytest.fail("An old session must not be overwritten by an empty one")


async def test_a_reopened_turn_keeps_the_complete_usage_it_has_spent():
    store, started = CrashingStore(), asyncio.Event()
    spent = ModelUsage(13, 2, cache_write_tokens=5, cost=0.5)

    async def respond(request: ModelRequest) -> AsyncIterator[ModelChunk]:
        if isinstance(request.messages[-1], ToolMessage):
            started.set()
            await asyncio.Event().wait()
        yield ModelChunk(tool_call=ToolCall("note"), usage=spent)

    async with _desk(CallbackModel(respond)).session(id="case", store=store) as session:
        await session.submit("Note")
        await asyncio.wait_for(started.wait(), _WAIT_SECONDS)
        store.die()
    store.restart()
    more = ModelUsage(4, 1, cache_write_tokens=1, cost=0.25)
    model = ScriptedModel([reply("done", usage=more)])
    async with _desk(model).session(id="case", store=store) as session:
        assert session.usage == spent
        await session.resume()
        await asyncio.wait_for(session.wait_until_idle(), _WAIT_SECONDS)
        ended = session.last(TurnEndedEvent)
        assert ended is not None
        assert ended.usage == ModelUsage(17, 3, cache_write_tokens=6, cost=0.75)


async def test_messages_written_without_their_checkpoint_are_ignored():
    store = CommitRecorder()
    async with Agent(model=ScriptedModel(["hi"])).session(id="case", store=store) as session:
        await session.run("hello")
        position = store.commits[-1].checkpoint.next_position
    orphan = StoredMessage(position, UserMessage("never committed"))
    store.messages["case"][position] = orphan.to_json()
    async with Agent(model=ScriptedModel([])).session(id="case", store=store) as session:
        assert [message.text for message in session.messages] == ["hello", "hi"]


async def test_stored_values_round_trip_as_text_and_as_documents():
    store = CommitRecorder()
    agent = _desk(ScriptedModel([call("read", page=1), "done"]))
    async with agent.session(id="case", store=store) as session:
        image = await session.assets.put(b"\x00\xff", media_type="image/png")
        await session.run(UserMessage((ImageReference(image),)))
    assert sum(len(commit.messages) for commit in store.commits) == 4
    for commit in store.commits:
        checkpoint = commit.checkpoint
        assert SessionCheckpoint.from_json(checkpoint.to_json()) == checkpoint
        assert SessionCheckpoint.from_dict(checkpoint.to_dict()) == checkpoint
        for message in commit.messages:
            assert StoredMessage.from_json(message.to_json()) == message
            assert StoredMessage.from_dict(message.to_dict()) == message


@pytest.mark.parametrize(
    "message",
    [
        pytest.param(SystemMessage("rules", id="s"), id="system"),
        pytest.param(UserMessage((TextPart("hello"),), id="u"), id="user"),
        pytest.param(AssistantMessage("", (ToolCall("look", {}, "c"),), id="a"), id="assistant"),
        pytest.param(
            ToolMessage("seen", tool_call_id="c", revealed_tools=("next",), id="t"), id="tool"
        ),
    ],
)
def test_messages_stored_with_a_role_open_and_are_written_with_a_type(message):
    current = StoredMessage(0, message).to_dict()
    legacy = StoredMessage(0, message).to_dict()
    legacy["message"]["role"] = legacy["message"].pop("type")

    restored = StoredMessage.from_dict(legacy)

    assert restored.message == message
    assert restored.to_dict() == current
    assert current["message"]["type"] == message.type
    assert "role" not in current["message"]


@pytest.mark.parametrize(
    "tag",
    [
        pytest.param({}, id="missing"),
        pytest.param({"type": "unknown"}, id="unknown-type"),
        pytest.param({"role": "unknown"}, id="unknown-role"),
        pytest.param({"type": "unknown", "role": Role.USER}, id="type-wins"),
    ],
)
def test_a_stored_message_without_a_known_type_is_rejected(tag):
    with pytest.raises(SessionFormatError, match="stored message"):
        StoredMessage.from_dict({"position": 0, "message": {"content": "hello", **tag}})


async def test_a_damaged_image_is_rejected():
    store = CommitRecorder(documents=True)
    async with Agent(model=ScriptedModel(["seen"])).session(id="case", store=store) as session:
        image = await session.assets.put(b"pixels", media_type="image/png")
        await session.run(UserMessage((ImageReference(image),)))
    first = store.messages["case"][min(store.messages["case"])]
    first["assets"][0]["data"] = "Y29ycnVwdA=="
    with pytest.raises(SessionFormatError):
        async with Agent(model=ScriptedModel([])).session(id="case", store=store):
            pytest.fail("A damaged image must not be sent to a model")


def _with_unknown_field(record: dict) -> dict:
    return {**record, "added_later": {"nested": True}}


async def test_closed_steps_are_stored_by_name_and_read_with_fields_added_later():
    store = CommitRecorder(documents=True)
    agent = _desk(ScriptedModel([call("read", page=1), "done", "again"]))
    async with agent.session(id="case", store=store) as session:
        await session.run("Read")
        state = _without_file_times(session.state())
    steps = store.checkpoints["case"]["turns"][0]["steps"]
    assert steps == [{"start": 0, "boundary": 3}, {"start": 3, "boundary": 4}]
    _change(
        store,
        lambda document: {
            **document,
            "turns": [
                {**turn, "steps": list(map(_with_unknown_field, turn["steps"]))}
                for turn in document["turns"]
            ],
        },
    )
    async with agent.session(id="case", store=store) as session:
        assert _without_file_times(session.state()) == state
        await session.run("Again")
        assert session.messages[-1].text == "again"


async def test_earlier_steps_of_an_open_turn_are_read_with_fields_added_later():
    store, started = CrashingStore(), asyncio.Event()

    async def respond(request: ModelRequest) -> AsyncIterator[ModelChunk]:
        if isinstance(request.messages[-1], ToolMessage):
            started.set()
            await asyncio.Event().wait()
        yield ModelChunk(tool_call=ToolCall("note"))

    async with _desk(CallbackModel(respond)).session(id="case", store=store) as session:
        await session.submit("Note")
        await asyncio.wait_for(started.wait(), _WAIT_SECONDS)
        store.die()
    store.restart()
    earlier = store.checkpoints["case"]["turn"]["earlier"]
    assert earlier == [{"start": 0, "outcome": "completed", "answered": True}]
    _change(
        store,
        lambda document: {
            **document,
            "turn": {**document["turn"], "earlier": list(map(_with_unknown_field, earlier))},
        },
    )
    async with _desk(ScriptedModel(["done"])).session(id="case", store=store) as session:
        step = session.log.current_turn().steps[0]
        assert (step.reason, step.answered) == (StepOutcome.COMPLETED, True)
        await session.resume()
        await asyncio.wait_for(session.wait_until_idle(), _WAIT_SECONDS)
        ended = session.last(TurnEndedEvent)
        assert ended is not None
        assert session.messages[-1].text == "done"
    (turn,) = store.checkpoint("case").turns
    assert [(step.start, step.boundary) for step in turn.steps] == [(0, 3), (3, 4)]


class Rows(SessionStore):
    def __init__(self, rows: list[str], checkpoint: str) -> None:
        self.rows = rows
        self.checkpoint = checkpoint

    async def read(self, session_id: str) -> StoredSession | None:
        return StoredSession(list(self.rows), self.checkpoint)

    async def write(self, commit: SessionCommit) -> None:
        pytest.fail("A session that cannot be read must not be written")


async def _stored_greeting() -> tuple[str, str, str]:
    store = CommitRecorder()
    async with Agent(model=ScriptedModel(["hi"])).session(id="case", store=store) as session:
        await session.run("hello")
    rows = store.messages["case"]
    return rows[0], rows[1], store.checkpoints["case"]


@pytest.mark.parametrize(
    "order",
    [
        pytest.param((0, 1, 1), id="identical"),
        pytest.param((0, 1, 2), id="conflicting"),
        pytest.param((1, 0, 2), id="nonadjacent-unsorted"),
    ],
)
async def test_two_messages_at_one_position_are_rejected_before_the_session_opens(order):
    question, answer, checkpoint = await _stored_greeting()
    secret = StoredMessage(1, AssistantMessage("secret reply")).to_json()
    candidates = (question, answer, secret)
    store = Rows([candidates[index] for index in order], checkpoint)
    rows = list(store.rows)
    with pytest.raises(SessionFormatError, match="two messages at position 1") as raised:
        async with Agent(model=ScriptedModel([])).session(id="case", store=store):
            pytest.fail("A session with two messages at one position must not open")
    assert "secret" not in str(raised.value)
    assert "hi" not in str(raised.value).replace("'case'", "")
    assert store.rows == rows


async def test_messages_in_any_order_are_read_by_their_position():
    question, answer, checkpoint = await _stored_greeting()
    store = Rows([answer, question], checkpoint)
    async with Agent(model=ScriptedModel([])).session(id="case", store=store) as session:
        assert [message.text for message in session.messages] == ["hello", "hi"]
