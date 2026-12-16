import asyncio

import pytest

from harnessed import Agent, Approvals, Plugin, tool
from harnessed.events import ApprovalRequestedEvent, ApprovalResolvedEvent
from harnessed.events.unions import SESSION_EVENT_TYPES
from harnessed.models import ApprovalResponse, Decision, ToolCall
from harnessed.testing import ScriptedModel, call
from tests._commits import CommitRecorder
from tests._crashes import CrashingStore, finish

_WAIT_SECONDS = 5
_SCOPE = "tool-policy"


SENT: list[str] = []


class Mail(Plugin):
    """A write that must run once, and only after a person allowed it."""

    @tool
    async def send(self, to: str) -> str:
        SENT.append(to)
        return f"sent to {to}"


def _tags(value: object) -> set[str]:
    if isinstance(value, dict):
        own = {value["type"]} if isinstance(value.get("type"), str) else set()
        return own.union(*(_tags(item) for item in value.values()))
    if isinstance(value, list | tuple):
        return set().union(*(_tags(item) for item in value))
    return set()


def _event_tags(store: CommitRecorder) -> set[str]:
    return {tag for commit in store.commits for tag in _tags(commit.checkpoint.to_dict())}


class Remember:
    async def ask(self, request: ApprovalRequestedEvent) -> ApprovalResponse:
        return ApprovalResponse(Decision.ALLOW, remember=True)


class Once:
    async def ask(self, request: ApprovalRequestedEvent) -> ApprovalResponse:
        return ApprovalResponse(Decision.ALLOW)


async def _granted(store: CommitRecorder, tool_name: str = "work") -> str:
    async with Agent(model=ScriptedModel([])).session(id="case", store=store) as session:
        await session.approvals.request(ToolCall(tool_name), "Authorize", approver=Remember())
        grant = session.approvals.grant_for(tool_name, scope=_SCOPE)
        assert grant is not None
        return grant.request_id


async def test_a_pending_request_still_needs_an_answer_after_a_crash():
    store, asked = CrashingStore(), asyncio.Event()
    SENT.clear()

    async def wait_forever(request: ApprovalRequestedEvent) -> ApprovalResponse:
        asked.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    first = Agent(
        model=ScriptedModel([call("send", to="ana")]),
        approvals=Approvals(ask=[Mail.send], approver=wait_forever),
        plugins=[Mail()],
    )
    async with first.session(id="case", store=store) as session:
        await session.submit("Mail Ana")
        await asyncio.wait_for(asked.wait(), _WAIT_SECONDS)
        store.die()
    store.restart()
    (pending,) = store.checkpoints["case"]["pending_approvals"]
    assert pending["call"]["name"] == "send"
    assert pending["call"]["arguments"] == {"to": "ana"}
    assert not store.checkpoints["case"]["grants"]
    assert not _event_tags(store) & SESSION_EVENT_TYPES.keys()

    requests: list[ApprovalRequestedEvent] = []

    async def allow(request: ApprovalRequestedEvent) -> ApprovalResponse:
        requests.append(request)
        return ApprovalResponse(Decision.ALLOW)

    again = Agent(
        model=ScriptedModel(["sent"]),
        approvals=Approvals(ask=[Mail.send], approver=allow),
        plugins=[Mail()],
    )
    async with again.session(id="case", store=store) as session:
        assert not session.approvals.pending
        assert SENT == []
        await finish(session)
    (request,) = requests
    assert request.call.arguments == {"to": "ana"}
    assert request.request_id != pending["request_id"]
    assert SENT == ["ana"]


async def test_a_remembered_grant_applies_only_to_its_tool_and_scope():
    store = CommitRecorder(documents=True)
    request_id = await _granted(store)
    (grant,) = store.checkpoints["case"]["grants"]
    assert (grant["request_id"], grant["tool"], grant["scope"]) == (request_id, "work", _SCOPE)
    assert not _event_tags(store) & SESSION_EVENT_TYPES.keys()

    asked: list[str] = []

    class Deny:
        async def ask(self, request: ApprovalRequestedEvent) -> ApprovalResponse:
            asked.append(f"{request.call.name}@{request.scope}")
            return ApprovalResponse(Decision.DENY)

    async with Agent(model=ScriptedModel([])).session(id="case", store=store) as session:
        assert session.approvals.grant_for("work", scope="other") is None
        assert session.approvals.grant_for("rest", scope=_SCOPE) is None
        same = await session.approvals.request(ToolCall("work"), "Again", approver=Deny())
        other = await session.approvals.request(ToolCall("rest"), "Other", approver=Deny())
    assert (same, other) == (Decision.ALLOW, Decision.DENY)
    assert asked == [f"rest@{_SCOPE}"]


async def test_one_off_and_revoked_permissions_are_not_stored_as_grants():
    store = CommitRecorder(documents=True)
    revoked = await _granted(store, "revoked")
    async with Agent(model=ScriptedModel([])).session(id="case", store=store) as session:
        assert await session.approvals.request(ToolCall("once"), "Once", approver=Once()) is (
            Decision.ALLOW
        )
        await session.approvals.revoke(revoked)
    assert store.checkpoints["case"]["grants"] == []
    assert store.checkpoints["case"]["pending_approvals"] == []
    async with Agent(model=ScriptedModel([])).session(id="case", store=store) as session:
        assert session.approvals.grants == ()
        assert session.approvals.grant_for("once", scope=_SCOPE) is None


@pytest.mark.parametrize(
    "damage",
    [
        pytest.param(lambda grants: "everything", id="not-a-list"),
        pytest.param(lambda grants: [{**grants[0], "scope": None}], id="no-scope"),
        pytest.param(lambda grants: [{"request_id": grants[0]["request_id"]}], id="no-tool"),
    ],
)
async def test_unreadable_grants_are_dropped_and_the_conversation_is_kept(damage, caplog):
    store = CommitRecorder(documents=True)
    async with Agent(model=ScriptedModel(["hi"])).session(id="case", store=store) as session:
        await session.run("hello")
    await _granted(store)
    document = store.checkpoints["case"]
    store.checkpoints["case"] = {**document, "grants": damage(document["grants"])}
    async with Agent(model=ScriptedModel([])).session(id="case", store=store) as session:
        assert session.approvals.grants == ()
        assert [message.text for message in session.messages] == ["hello", "hi"]
    assert "grants" in caplog.text


async def test_a_pending_request_never_turns_into_a_grant():
    store, asked = CrashingStore(), asyncio.Event()

    class Absent:
        async def ask(self, request: ApprovalRequestedEvent) -> ApprovalResponse:
            asked.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    async with Agent(model=ScriptedModel([])).session(id="case", store=store) as session:
        waiting = asyncio.create_task(
            session.approvals.request(ToolCall("work"), "Authorize", approver=Absent())
        )
        await asyncio.wait_for(asked.wait(), _WAIT_SECONDS)
        await session.flush()
        store.die()
        waiting.cancel()
    store.restart()
    document = store.checkpoints["case"]
    (pending,) = document["pending_approvals"]
    forged = {**pending, "decision": "allow", "remember": True, "status": "answered"}
    store.checkpoints["case"] = {**document, "pending_approvals": [forged]}
    async with Agent(model=ScriptedModel([])).session(id="case", store=store) as session:
        assert session.approvals.grants == ()
        assert session.approvals.grant_for("work", scope=_SCOPE) is None


async def test_commits_still_hand_over_the_approval_events():
    store = CommitRecorder()
    request_id = await _granted(store)
    events = [event for event in store.events("case") if isinstance(event, ApprovalRequestedEvent)]
    resolved = [e for e in store.events("case") if isinstance(e, ApprovalResolvedEvent)]
    assert [event.request_id for event in events] == [request_id]
    assert [event.remember for event in resolved] == [True]
