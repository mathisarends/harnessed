import asyncio
import json
from pathlib import Path

import pytest

from harnessed import Agent, Approvals, Plugin, SessionStatus, tool
from harnessed.errors import SessionFormatError
from harnessed.models import AssistantMessage, ImageReference, ModelUsage, ToolMessage, ToolStatus
from harnessed.sessions import SessionValue
from harnessed.sessions.conversion import convert_session
from harnessed.testing import ScriptedModel
from tests._commits import CommitRecorder

_FIXTURES = Path(__file__).with_name("fixtures")
_COMMITS = json.loads((_FIXTURES / "session-0.37.json").read_text(encoding="utf-8"))
"""Every commit of one session, written by the released Harnessed 0.37.0."""
_WAIT_SECONDS = 5


class Shop(Plugin, provides=True):
    total = SessionValue(int, key="shop.total", default=0)

    def __init__(self, orders: list[str]) -> None:
        super().__init__()
        self.orders = orders

    @tool(readonly=True)
    async def stock(self) -> str:
        return "apple pear plum"

    @tool
    async def order(self, item: str) -> str:
        self.orders.append(item)
        return f"Ordered {item}."


def _documents(commits: int) -> tuple[dict, list[dict]]:
    """What a 0.37 store held after this many commits."""
    written = _COMMITS[:commits]
    snapshot = [commit["snapshot"] for commit in written if commit["snapshot"] is not None][-1]
    return snapshot, [entry for commit in written for entry in commit["journal"]]


async def _converted(commits: int) -> CommitRecorder:
    store = CommitRecorder()
    await store.write(convert_session(*_documents(commits)))
    return store


def _has_work(commits: int) -> bool:
    entries = [entry["record"]["type"] for c in _COMMITS[:commits] for entry in c["journal"]]
    queued = entries.count("inbox.added") - entries.count("user.message")
    return entries.count("turn.started") != entries.count("turn.ended") or queued > 0


@pytest.mark.parametrize("commits", range(1, len(_COMMITS) + 1))
async def test_a_stored_session_continues_from_every_commit_after_its_conversion(commits):
    store, orders = await _converted(commits), []
    model = ScriptedModel(["continued"] * 4)
    agent = Agent(
        model=model, plugins=[Shop(orders)], approvals=Approvals(allow=[Shop.order, Shop.stock])
    )
    async with agent.session(id="shop", store=store) as session:
        if _has_work(commits):
            assert session.status is SessionStatus.PAUSED
        if session.status is SessionStatus.PAUSED:
            await session.resume()
            await asyncio.wait_for(session.wait_until_idle(), _WAIT_SECONDS)
        if not _has_work(commits):
            await session.run("Anything else?")
        assert session.messages[-1].text == "continued"
        calls = [
            call.id
            for message in session.messages
            if isinstance(message, AssistantMessage)
            for call in message.tool_calls
        ]
        results = [m.tool_call_id for m in session.messages if isinstance(m, ToolMessage)]
        assert results == calls
    # An order that had started may have been placed, so it is never repeated.
    assert orders == []


async def test_the_complete_session_keeps_its_conversation_and_resources():
    store = await _converted(len(_COMMITS))
    agent = Agent(model=ScriptedModel(["continued"]), plugins=[Shop([])])
    async with agent.session(id="shop", store=store) as session:
        assert session.scope[Shop].total.get() == 1
        summary, *rest = session.messages
        assert summary.text.startswith("Conversation summary:")
        assert [message.text for message in rest][-3:] == [
            "Ordered the apple.",
            "Thanks",
            "You are welcome.",
        ]
        state = session.state()
        (spilled,) = state.files
        assert spilled.text == "apple pear plum " * 20


async def test_an_image_is_carried_over_with_its_message():
    store = await _converted(5)
    async with Agent(model=ScriptedModel([])).session(id="shop", store=store) as session:
        (image,) = [
            part
            for message in session.messages
            if not isinstance(message.content, str)
            for part in message.content
            if isinstance(part, ImageReference)
        ]
        assert await session.assets.read(image.asset) == b"red square"


async def test_a_receipt_without_a_review_is_not_executed_again():
    # The order finished, but its result had not reached the conversation yet.
    store, orders = await _converted(20), []
    agent = Agent(
        model=ScriptedModel(["continued", "continued"]),
        plugins=[Shop(orders)],
        approvals=Approvals(allow=[Shop.order, Shop.stock]),
    )
    async with agent.session(id="shop", store=store) as session:
        await session.resume()
        await asyncio.wait_for(session.wait_until_idle(), _WAIT_SECONDS)
        order = next(m for m in session.messages if isinstance(m, ToolMessage))
        assert (order.text, order.status) == ("Ordered apple.", ToolStatus.OK)
    assert orders == []


@pytest.mark.parametrize("encoding", ["dict", "json", "bytes"])
def test_documents_can_be_passed_as_stored(encoding):
    encode = {
        "dict": lambda document: document,
        "json": json.dumps,
        "bytes": lambda document: json.dumps(document).encode(),
    }[encoding]
    snapshot, journal = _documents(20)
    expected = convert_session(snapshot, journal)
    converted = convert_session(encode(snapshot), map(encode, reversed(journal)))
    assert converted == expected
    assert converted.session_id == "shop" and converted.events == ()


def test_a_journal_with_a_gap_is_rejected():
    snapshot, journal = _documents(20)
    with pytest.raises(SessionFormatError, match="does not continue"):
        convert_session(snapshot, [*journal[:-2], journal[-1]])


async def test_an_unconverted_session_is_rejected_with_a_pointer_to_the_conversion():
    store = CommitRecorder()
    store.messages["shop"] = {}
    store.checkpoints["shop"] = _documents(20)[0]
    with pytest.raises(SessionFormatError, match="convert_session"):
        async with Agent(model=ScriptedModel([])).session(id="shop", store=store):
            pytest.fail("An old snapshot must not open as an empty conversation")


async def _reopen_fixture(name: str) -> tuple[str, CommitRecorder]:
    document = json.loads((_FIXTURES / name).read_bytes())
    commit = convert_session(document["snapshot"], document["journal"])
    store = CommitRecorder()
    await store.write(commit)
    return commit.session_id, store


async def test_usage_and_children_stored_before_0_35_are_kept():
    session_id, store = await _reopen_fixture("recovery-v6-usage.json")
    async with Agent(model=ScriptedModel([])).session(id=session_id, store=store) as session:
        assert session.usage == ModelUsage(13, 2, cache_write_tokens=5, cost=0.5)
        (child,) = session.children
        assert child.id == "fixture-child"
        assert child.usage == ModelUsage(19, 3, cost=0.25)


async def test_a_denied_tool_stored_by_0_35_stays_denied():
    session_id, store = await _reopen_fixture("recovery-v7-tool-policy.json")
    model = ScriptedModel(["continued"])
    async with Agent(model=model).session(id=session_id, store=store) as session:
        assert session.status is SessionStatus.PAUSED
        await session.resume()
        await asyncio.wait_for(session.wait_until_idle(), _WAIT_SECONDS)
        assert session.messages[-1].text == "continued"
    (request,) = model.requests
    (denial,) = [message for message in request.messages if isinstance(message, ToolMessage)]
    assert denial.text == "Denied by policy"


async def test_a_child_receipt_stored_by_0_36_is_its_first_run():
    session_id, store = await _reopen_fixture("recovery-v8-child.json")
    async with Agent(model=ScriptedModel([])).session(id=session_id, store=store) as session:
        (child,) = session.children
        (run,) = child.runs
        assert (run.run_id, run.text) == ("original-call", "Original child answer")


async def test_a_session_without_a_journal_is_converted():
    document = json.loads((_FIXTURES / "recovery-v6.json").read_bytes())
    commit = convert_session(document["snapshot"])
    assert [message.message.text for message in commit.messages] == ["Conversation baseline"]
