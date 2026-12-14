import asyncio
from importlib import import_module

import pytest

from harnessed import Agent, Approvals, ReActLoop
from harnessed.models import Role, ToolStatus
from harnessed.plugins import Subagents
from harnessed.testing import ScriptedModel

_TIMEOUT_SECONDS = 5


@pytest.mark.parametrize(
    ("deny", "expected_status", "expected_children"),
    [(False, ToolStatus.OK, 1), (True, ToolStatus.DENIED, 0)],
)
async def test_application_loop_switches_back_without_leaking_booking_details(
    deny: bool, expected_status: ToolStatus, expected_children: int
):
    demo = import_module("examples.applications.26_custom_loop")
    guide = ScriptedModel(["Take the stairs"])
    agent = Agent(
        model=ScriptedModel(["workshop", "ordinary"]),
        approvals=Approvals(deny=[Subagents.delegate] if deny else []),
        plugins=[demo.Venue(), Subagents({"guide": Agent(model=guide)})],
    )
    async with asyncio.timeout(_TIMEOUT_SECONDS), agent.session() as session:
        async with session.mount(demo.WorkshopLoop()):
            result = await session.run("private booking number")
            assert [r.status for _, r in result.tool_calls] == [ToolStatus.OK, expected_status]
            assert session.model_request_count == 1
            assert len(session.children) == expected_children
        assert session.plugin(ReActLoop)
        normal = await session.run("continue")
        assert normal.text == "ordinary"
    assert len(guide.requests) == expected_children
    assert "private booking number" not in repr(guide.requests)
    rooms = [m.text for request in guide.requests for m in request.messages if m.role == Role.TOOL]
    assert rooms == ["Room 12"] * expected_children
