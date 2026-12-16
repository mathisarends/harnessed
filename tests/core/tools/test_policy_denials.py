import pytest

from harnessed import Agent, Decision, Plugin, hook, tool
from harnessed.events import ToolPolicyAppliedEvent
from harnessed.hooks import Denial, ToolPolicy
from harnessed.models import ToolStatus
from harnessed.models.messages import DenialSource
from harnessed.testing import ScriptedModel, call

REASON = "Call lookup first; write needs its result."


class Notes(Plugin):
    @tool
    async def write(self) -> str:
        pytest.fail("A denied tool ran")

    @tool
    async def lookup(self) -> str:
        return "found"


class LookupFirst(Plugin):
    @hook(ToolPolicy)
    async def _order(self, event, next_):
        if event.matches(Notes.write):
            return Denial(REASON)
        return await next_()


async def test_a_denial_reason_reaches_the_model_and_the_policy_record():
    model = ScriptedModel([call("write"), "done"])
    async with Agent(model=model, plugins=[Notes(), LookupFirst()]).session() as session:
        result = await session.run("Write it down")
        applied = session.last(ToolPolicyAppliedEvent)

    denied = result.tool_calls[0][1]
    assert (denied.status, denied.denied_by, denied.content) == (
        ToolStatus.DENIED,
        DenialSource.POLICY,
        REASON,
    )
    assert (applied.decision, applied.reason) == (Decision.DENY, REASON)
    assert model.requests[1].messages[-1].text == REASON


async def test_an_outer_policy_hook_sees_the_denial_of_an_inner_one():
    seen = []

    class Audit(Plugin):
        @hook(ToolPolicy, priority=-100)
        async def _observe(self, event, next_):
            decision = await next_()
            seen.append(decision)
            return decision

    model = ScriptedModel([call("write"), "done"])
    await Agent(model=model, plugins=[Notes(), LookupFirst(), Audit()]).run("Write it down")
    assert seen == [Denial(REASON)]


async def test_a_bare_deny_keeps_the_generic_reason_and_records_none():
    class DenyAll(Plugin):
        @hook(ToolPolicy)
        async def _deny(self, event, next_):
            return Decision.DENY

    model = ScriptedModel([call("write"), "done"])
    async with Agent(model=model, plugins=[Notes(), DenyAll()]).session() as session:
        result = await session.run("Write it down")
        applied = session.last(ToolPolicyAppliedEvent)

    assert result.tool_calls[0][1].content == "Denied by policy"
    assert (applied.decision, applied.reason) == (Decision.DENY, None)


async def test_a_policy_hook_returning_another_type_fails_the_call(caplog):
    class Broken(Plugin):
        @hook(ToolPolicy)
        async def _broken(self, event, next_):
            return "deny"

    model = ScriptedModel([call("lookup"), "done"])
    result = await Agent(model=model, plugins=[Notes(), Broken()]).run("Look it up")
    assert result.tool_calls[0][1].status is ToolStatus.ERROR
    assert "ToolPolicy hooks must return a Decision or a Denial" in caplog.text


@pytest.mark.parametrize("reason", ["", "  \n"])
def test_a_denial_needs_a_reason(reason):
    with pytest.raises(ValueError, match="needs a reason"):
        Denial(reason)


def test_only_a_denial_records_a_reason():
    with pytest.raises(ValueError, match="Only a denial carries a reason"):
        ToolPolicyAppliedEvent("call", Decision.ALLOW, reason=REASON)
