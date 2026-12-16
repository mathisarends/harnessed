from harnessed import Agent, Approvals, Compaction, Context, Decision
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


async def test_only_the_current_summary_leads_and_lookalike_messages_stay_ordinary():
    store = CommitRecorder()
    live, state = await _compacted_twice(store)
    summaries = [entry for entry in live if _is_summary(entry)]
    assert summaries == [live[0]]
    lookalikes = [
        entry for entry in live if entry[1].startswith("compaction:") and entry != live[0]
    ]
    assert [entry[1] for entry in lookalikes] == ["compaction:later", "compaction:fifth"]
    assert all(entry[0] == UserMessage.__name__ for entry in lookalikes)
    assert [entry.summary for entry in state.history] == [True] + [False] * (len(live) - 1)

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
    assert [entry.summary for entry in legacy.history] == [entry.summary for entry in state.history]
    assert SessionState.from_json(state.to_json().replace(',"summary":false', "")) == state
    async with Agent(model=ScriptedModel([])).session(state=legacy) as session:
        assert _conversation(session.messages) == live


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
    assert forked.history[0].summary
    ordinary = [entry.message.id for entry in forked.history[1:] if not entry.summary]
    assert "compaction:later" in ordinary and "compaction:fifth" in ordinary
    assert "compaction:ask" in ordinary
