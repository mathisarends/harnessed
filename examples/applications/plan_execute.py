"""Run with: uv run python -m examples.applications.plan_execute"""

import asyncio
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from harnessed import Agent, Plugin, hook, tool
from harnessed.hooks import CallTools, DecideStep, Next, StepAction, UseModel
from harnessed.models import Model, ModelInfo, ToolCall, ToolStatus
from harnessed.testing import ScriptedModel, call
from harnessed.tools import tool_name

type Warehouse = Literal["Berlin", "Hamburg", "Munich"]
type Route = Annotated[list[Warehouse], Field(min_length=1, max_length=3)]

_route_adapter = TypeAdapter[list[Warehouse]](Route)


class PlanAndExecute(Plugin):
    def __init__(self, planner: Model) -> None:
        super().__init__()
        self.planner = planner

    @tool(description="Plan which warehouses to check for stock.")
    async def plan(self, warehouses: Route) -> str:
        return f"Checking {', '.join(warehouses)}."

    @tool(readonly=True, parallel=True, description="Look up units in one warehouse.")
    async def stock(self, warehouse: Warehouse) -> str:
        units = {"Berlin": 4, "Hamburg": 7, "Munich": 2}
        return f"{warehouse} has {units[warehouse]} units."

    @hook(DecideStep)
    async def choose(self, event: DecideStep, next_: Next[StepAction]) -> StepAction:
        completed = event.session.log.current_turn().completed_tools
        if not completed:
            return UseModel(self.planner)

        last = completed[-1]
        if last.call.name == tool_name(PlanAndExecute.plan) and last.status is ToolStatus.OK:
            route = _route_adapter.validate_python(last.call.arguments["warehouses"])
            name = tool_name(PlanAndExecute.stock)
            calls = tuple(ToolCall(name, {"warehouse": city}) for city in route)
            return CallTools(calls)

        return await next_()


async def main() -> None:
    planner = ScriptedModel(
        [call(PlanAndExecute.plan, warehouses=["Berlin", "Hamburg"])],
        info=ModelInfo("planner"),
    )
    model = ScriptedModel(["Berlin and Hamburg have 11 units in total."])
    agent = Agent(
        model=model,
        instructions="Plan the stock checks with plan, then summarize their results.",
        plugins=[PlanAndExecute(planner)],
    )
    result = await agent.run("How many units do we have in Berlin and Hamburg?", max_steps=3)
    for action, receipt in result.tool_calls:
        print(action.name, receipt.text)
    print(result.text)
    assert len(planner.requests) == len(model.requests) == 1
    assert len(result.tool_calls) == 3 and result.completed


if __name__ == "__main__":
    asyncio.run(main())
