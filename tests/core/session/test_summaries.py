import json

import pytest

from harnessed import Agent, Approvals, Compaction, Context, Decision
from harnessed.errors import SessionFormatError
from harnessed.models import Message, SystemMessage, UserMessage
from harnessed.plugins import Subagents
from harnessed.sessions import SessionState, StoredMessage
from harnessed.testing import ExtractiveSummarizer, ScriptedModel, call
from tests._commits import CommitRecorder

_LOOKALIKES = ("one", "compaction:2", "compaction:3")


def _compacting(model: ScriptedModel, **options) -> Agent:
    compaction = Compaction(
        trigger=lambda _: False,
        keep_last_steps=1,
        summarizer=ExtractiveSummarizer(),
        max_summary_tokens=8,
    )
    return Agent(model=model, context=Context(compaction=compaction), **options)


def _conversation(messages: tuple[Message, ...]) -> list[tuple[str, str, str]]:
    return [
        (type(message).__name__, message.id, message.text)
        for message in messages
        if message.id != "system"
    ]


def _is_summary(entry: tuple[str, str, str]) -> bool:
    kind, _, text = entry
    return kind == SystemMessage.__name__ and text.startswith("Conversation summary:")


async def test_imported_messages_keep_their_order_whatever_their_ids():
    imported = [UserMessage(f"message {i}", id=id) for i, id in enumerate(_LOOKALIKES)]
    state = SessionState.from_messages(imported)
    store = CommitRecorder()
    agent = Agent(model=ScriptedModel(["answer"]))
    async with agent.session(id="case", state=state, store=store) as session:
        await session.run("next")
        live = _conversation(session.messages)
    assert [entry[1] for entry in live[:3]] == list(_LOOKALIKES)
    assert [entry[2] for entry in live] == ["message 0", "message 1", "message 2", "next", "answer"]
    async with Agent(model=ScriptedModel([])).session(id="case", store=store) as session:
        assert _conversation(session.messages) == live
    assert [entry.message.id for entry in store.history("case")][:3] == list(_LOOKALIKES)
    assert not any(entry.summary for entry in state.history)


async def _compacted_twice(
    store: CommitRecorder,
) -> tuple[list[tuple[str, str, str]], SessionState]:
    model = ScriptedModel(["a1", "a2", "a3", "a4", "a5"])
    async with _compacting(model).session(id="case", store=store) as session:
        await session.run(UserMessage("First " * 40, id="compaction:1"))
        await session.run("Second")
        assert await session.compact() is not None
        await session.append_message(UserMessage("A note", id="compaction:note"))
        await session.run(UserMessage("Third", id="compaction:third"))
        await session.run("Fourth")
        assert await session.compact() is not None
        await session.append_message(UserMessage("Later", id="compaction:later"))
        await session.run(UserMessage("Fifth", id="compaction:fifth"))
        return _conversation(session.messages), session.state()


async def test_the_current_summary_follows_kept_messages_and_lookalikes_stay_ordinary():
    store = CommitRecorder()
    live, state = await _compacted_twice(store)
    (summary,) = [entry for entry in live if _is_summary(entry)]
    position = live.index(summary)
    assert [text for _, _, text in live[:position]] == ["Second"]
    lookalikes = [entry for entry in live[position + 1 :] if entry[1].startswith("compaction:")]
    assert [entry[1] for entry in lookalikes] == ["compaction:later", "compaction:fifth"]
    assert all(entry[0] == UserMessage.__name__ for entry in lookalikes)
    flags = [entry.summary for entry in state.history]
    assert flags == [index == position for index in range(len(live))]

    stored = [StoredMessage.from_json(row) for row in store.messages["case"].values()]
    flagged = [message for message in stored if message.summary]
    assert len(flagged) == 2
    assert all(isinstance(message.message, SystemMessage) for message in flagged)
    assert not any(
        isinstance(message.message, SystemMessage) for message in stored if not message.summary
    )
    async with Agent(model=ScriptedModel([])).session(id="case", store=store) as session:
        assert _conversation(session.messages) == live


async def test_an_exported_compacted_state_imports_with_its_summary():
    live, state = await _compacted_twice(CommitRecorder())
    exported = SessionState.from_json(state.to_json())
    assert exported == state
    async with Agent(model=ScriptedModel([])).session(state=exported) as session:
        assert _conversation(session.messages) == live


async def test_a_state_exported_by_0_37_marks_its_summary_by_the_old_id():
    live, state = await _compacted_twice(CommitRecorder())
    document = state.to_dict()
    for entry in document["history"]:
        del entry["summary"]
    legacy = SessionState.from_dict(document)
    assert legacy == state
    payload = json.dumps(document).replace("compaction:", r"compaction\u003a")
    assert SessionState.from_json(payload) == state
    assert SessionState.from_json(payload.encode()) == state
    assert all("summary" not in entry for entry in document["history"])
    async with Agent(model=ScriptedModel([])).session(state=legacy) as session:
        assert _conversation(session.messages) == live


def test_only_an_exported_state_without_a_summary_flag_uses_the_id():
    message = SystemMessage("ordinary", id="compaction:note")
    stored = StoredMessage(0, message)
    document = stored.to_dict()
    state = SessionState.from_dict({"history": [document]})
    assert not state.history[0].summary
    del document["summary"]
    assert StoredMessage.from_dict(document) == stored


def test_an_old_export_cannot_supply_two_summaries():
    history = [
        {"position": i, "message": {"role": "system", "id": f"compaction:{i}", "content": "old"}}
        for i in range(2)
    ]
    with pytest.raises(SessionFormatError, match="at most one current summary"):
        SessionState.from_dict({"history": history})


async def test_a_fork_carries_only_the_current_summary_and_ordinary_messages():
    _, state = await _compacted_twice(CommitRecorder())
    parent = Agent(
        model=ScriptedModel([call("delegate", agent="review", task="Check", fork=True), "done"]),
        approvals=Approvals(default=Decision.ALLOW),
        plugins=[Subagents({"review": Agent(model=ScriptedModel(["checked"]))})],
    )
    store = CommitRecorder()
    async with parent.session(state=state, store=store) as session:
        result = await session.run(UserMessage("Delegate", id="compaction:ask"))
        (child,) = result.state.children
    async with Agent(model=ScriptedModel([])).session(id=child.id, store=store) as session:
        forked = session.state()
    assert [entry.summary for entry in forked.history].count(True) == 1
    assert [entry.summary for entry in forked.history][:3] == [
        entry.summary for entry in state.history
    ][:3]
    ordinary = [entry.message.id for entry in forked.history if not entry.summary]
    assert "compaction:later" in ordinary and "compaction:fifth" in ordinary
    assert "compaction:ask" in ordinary
