import asyncio
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

import pytest
from pydantic import BaseModel

from harnessed import (
    Agent,
    ApprovalRules,
    Approvals,
    Decision,
    Plugin,
    ToolError,
    tool,
)
from harnessed.errors import ConfigError
from harnessed.events import ToolCallRequestedEvent
from harnessed.models import (
    ImagePart,
    ModelRequest,
    SystemMessage,
    TextPart,
    ToolCall,
    ToolKind,
    ToolMessage,
    ToolResult,
    ToolStatus,
)
from harnessed.plugins import LocalWorkspace, ShellTools, Subagents, ToolSearch
from harnessed.testing import ScriptedModel, call
from harnessed.tools import ToolInvocation
from tests._crashes import WAIT_SECONDS, CrashingStore, finish
from tests._skills import SKILL_TOOLS, own_tools

pytest.importorskip("pydantic_monty")

from harnessed.plugins.code_mode import CodeMode

ALLOW = Approvals(default=Decision.ALLOW)


class Status(StrEnum):
    OPEN = "open"
    PAID = "paid"


class Order(BaseModel):
    id: int
    total: float
    status: Status = Status.OPEN


@dataclass(frozen=True)
class Parcel:
    order_id: int
    delivered: bool


class Orders(Plugin):
    def __init__(self, *, hang_on: int | None = None) -> None:
        super().__init__()
        self.hang_on = hang_on
        self.reached = asyncio.Event()
        self.refunded: list[int] = []

    @tool(readonly=True, parallel=True, description="List the orders with a status.")
    def list_orders(self, status: Status = Status.OPEN) -> list[Order]:
        return [Order(id=number, total=number * 10, status=status) for number in range(1, 6)]

    @tool(readonly=True, parallel=True, description="Track a parcel.")
    async def track(self, order_id: int) -> Parcel | None:
        await self._hang(order_id)
        return Parcel(order_id, delivered=True) if order_id < 10 else None

    @tool(description="Refund one order in full.")
    async def refund(self, order_id: int) -> str:
        await self._hang(order_id)
        if order_id > 100:
            raise ToolError(f"Order {order_id} does not exist")
        self.recipe.refunded.append(order_id)
        return f"refunded {order_id}"

    async def _hang(self, order_id: int) -> None:
        if order_id == self.recipe.hang_on:
            self.recipe.reached.set()
            await asyncio.Event().wait()


def _script(code: str) -> ToolCall:
    return ToolCall("run_code", {"code": code}, id="script")


def _agent(
    *codes: str,
    plugins: Sequence[Plugin] | None = None,
    code_mode: CodeMode | None = None,
    approvals: Approvals = ALLOW,
) -> tuple[Agent, ScriptedModel]:
    model = ScriptedModel([*(call("run_code", code=code) for code in codes), "done"])
    listed = [Orders()] if plugins is None else plugins
    agent = Agent(model=model, plugins=[*listed, code_mode or CodeMode()], approvals=approvals)
    return agent, model


async def _run(code: str, **options: object) -> ToolResult:
    agent, _ = _agent(code, **options)
    async with asyncio.timeout(WAIT_SECONDS * 3):
        result = await agent.run("go")
    ((_, outcome),) = result.tool_calls
    return outcome


def _offered(request: ModelRequest) -> set[str]:
    return {definition.name for definition in own_tools(request.tools)}


def _instructions(request: ModelRequest) -> str:
    texts = [m.text for m in request.messages if isinstance(m, SystemMessage)]
    return "\n".join(texts)


async def test_one_script_combines_several_tool_calls():
    orders = Orders()
    code = """
import asyncio
orders = await list_orders(status="paid")
large = [order["id"] for order in orders if order["total"] > 30]
print("refunding", large)
await asyncio.gather(*[refund(order_id=number) for number in large])
"""
    agent, model = _agent(code, plugins=[orders])

    result = await agent.run("Refund the large orders")

    ((called, outcome),) = result.tool_calls
    assert called.name == "run_code"
    assert outcome.text == 'refunding [4, 5]\n["refunded 4", "refunded 5"]'
    assert sorted(orders.refunded) == [4, 5]
    assert _offered(model.requests[0]) == {"run_code"}
    assert [m.text for m in model.requests[1].messages if isinstance(m, ToolMessage)] == [
        outcome.text
    ]
    nested = [e for e in result.events if isinstance(e, ToolCallRequestedEvent)]
    assert [e.call.name for e in nested if e.parent_call_id] == ["list_orders", "refund", "refund"]


async def test_the_system_prompt_lists_every_function_with_its_types():
    agent, model = _agent()

    await agent.run("go")

    (definition,) = own_tools(model.requests[0].tools)
    assert definition.name == "run_code"
    assert "list_orders(status" in definition.description
    assert _instructions(model.requests[0]).endswith(
        "## Orders\n"
        'async def list_orders(*, status: Literal["open", "paid"] = "open") -> list[Order]'
        "\n    # List the orders with a status.\n"
        "async def refund(*, order_id: int) -> str  # Refund one order in full.\n"
        "async def track(*, order_id: int) -> Parcel | None  # Track a parcel.\n"
        'class Order(TypedDict): id: int; total: float; status: Literal["open", "paid"]\n'
        "class Parcel(TypedDict): order_id: int; delivered: bool"
    )


async def test_direct_tools_stay_tools_and_are_no_functions():
    agent, model = _agent(
        "await refund(order_id=1)", code_mode=CodeMode(direct=[Orders.refund, Status.OPEN])
    )

    result = await agent.run("go")

    assert _offered(model.requests[0]) == {"run_code", "refund"}
    assert "async def refund" not in _instructions(model.requests[0])
    assert "async def track" in _instructions(model.requests[0])
    assert "refund is not available in scripts. Call it as a tool of its own." in (
        result.tool_calls[0][1].text
    )


async def test_skills_are_loaded_without_a_script():
    agent, model = _agent()

    await agent.run("go")

    names = {definition.name for definition in model.requests[0].tools}
    assert names == {"run_code", *SKILL_TOOLS}
    assert "load_skill" not in _instructions(model.requests[0])


async def test_a_direct_reference_to_an_unlisted_tool_is_an_error():
    agent, _ = _agent(plugins=[], code_mode=CodeMode(direct=[Orders.refund]))

    with pytest.raises(ConfigError, match="refund"):
        await agent.run("go")


async def test_only_a_changed_group_is_listed_again():
    class Weather(Plugin):
        @tool(readonly=True)
        def forecast(self, city: str) -> str:
            return f"Sunny in {city}"

    model = ScriptedModel(["one", call("run_code", code="await forecast(city='Kiel')"), "two"])
    agent = Agent(model=model, plugins=[Orders(), CodeMode()])
    async with agent.session() as session:
        await session.run("First")
        async with session.mount(Weather()):
            result = await session.run("Second")

    first, second, _ = model.requests
    assert result.tool_calls[0][1].text == "Sunny in Kiel"
    assert second.messages[: len(first.messages)] == first.messages
    added = second.messages[len(first.messages) :]
    restated = "\n".join(m.text for m in added)
    assert "async def forecast(*, city: str) -> str" in restated
    assert "async def refund" not in restated
    assert first.tools == second.tools


@pytest.mark.parametrize(
    ("code", "text"),
    [
        pytest.param("1 + 1", "2", id="last-expression"),
        pytest.param("print('a')", "a", id="printed"),
        pytest.param("x = 1", "The script finished without output.", id="silent"),
        pytest.param("x = 1\\nprint(x)", "1", id="escaped-line-break"),
        pytest.param("print('a\\nb')", "a\nb", id="line-break-in-a-string"),
        pytest.param("(await track(order_id=1))['delivered']", "true", id="record"),
        pytest.param("await track(order_id=10) is None", "true", id="none"),
        pytest.param("print(signature('refund'))", None, id="signature"),
    ],
)
async def test_a_script_returns_its_output(code, text):
    outcome = await _run(code)

    assert outcome.status is ToolStatus.OK
    expected = "async def refund(*, order_id: int) -> str  # Refund one order in full."
    assert outcome.text == (expected if text is None else text)


def test_a_missing_extra_names_the_command_that_installs_it():
    program = """
import sys

sys.modules["pydantic_monty"] = None
try:
    import harnessed.plugins.code_mode
except ImportError as error:
    print(error)
"""
    completed = subprocess.run(
        [sys.executable, "-c", program], capture_output=True, text=True, check=True, timeout=60
    )

    assert completed.stdout.strip() == (
        "Install the code-mode extra with: uv add 'harnessed[code-mode]'"
    )


class Values(Plugin):
    @tool
    def number_text(self) -> str:
        return "42"

    @tool
    def maybe_number(self) -> int | str:
        return 42

    @tool
    def anything(self):
        return {"a": [1, None]}

    @tool
    def picture(self) -> ToolResult:
        return ToolResult(
            (TextPart("A cat"), ImagePart("https://example.com/cat.png"), TextPart("on a mat"))
        )

    @tool
    def nested(self) -> dict[str, list[Order]]:
        return {"open": [Order(id=1, total=2.5)]}


@pytest.mark.parametrize(
    ("expression", "value"),
    [
        pytest.param("number_text()", "'42'", id="text-stays-text"),
        pytest.param("maybe_number()", "42", id="union"),
        pytest.param("anything()", "{'a': [1, None]}", id="undeclared"),
        pytest.param(
            "picture()", "'A cat\\non a mat\\n[Scripts receive no images: 1 omitted]'", id="picture"
        ),
        pytest.param(
            "nested()", "{'open': [{'id': 1, 'total': 2.5, 'status': 'open'}]}", id="nested"
        ),
    ],
)
async def test_a_function_returns_its_declared_type(expression, value):
    outcome = await _run(f"print(repr(await {expression}))", plugins=[Values()])

    assert outcome.text == value


@pytest.mark.parametrize(
    ("code", "fragments"),
    [
        pytest.param(
            "await refund(id=2)",
            ["refund() got unexpected arguments: id", "async def refund(*, order_id: int) -> str"],
            id="unknown-argument",
        ),
        pytest.param(
            "await refund()",
            ["refund() is missing arguments: order_id", "async def refund(*, order_id: int)"],
            id="missing-argument",
        ),
        pytest.param(
            "await refund(1)", ["refund() takes keyword arguments only"], id="positional-argument"
        ),
        pytest.param(
            "await refund(order_id='x')",
            ["Input should be a valid integer", "async def refund(*, order_id: int) -> str"],
            id="wrong-type",
        ),
        pytest.param(
            "await refund_order(order_id=1)",
            ["'refund_order' is not defined", "Similar functions:\nasync def refund("],
            id="unknown-function",
        ),
        pytest.param(
            "signature('refunds')",
            ["There is no function 'refunds'", "async def refund("],
            id="unknown-signature",
        ),
        pytest.param("await refund(order_id=101)", ["Order 101 does not exist"], id="tool-error"),
        pytest.param("print('so far')\n1 / 0", ["ZeroDivisionError", "so far"], id="script-error"),
        pytest.param("def", ["SyntaxError"], id="syntax-error"),
        pytest.param("open('/etc/passwd')", ["open"], id="no-files"),
        pytest.param("import socket", ["socket"], id="no-network"),
    ],
)
async def test_an_error_names_what_to_change(code, fragments):
    outcome = await _run(code)

    assert outcome.status is ToolStatus.ERROR
    for fragment in fragments:
        assert fragment in outcome.text


async def test_a_script_handles_the_errors_of_its_calls():
    code = """
outcomes = []
for number in (1, 101):
    try:
        outcomes.append(await refund(order_id=number))
    except RuntimeError as error:
        outcomes.append(str(error))
try:
    await refund(number=1)
except TypeError:
    outcomes.append("type")
outcomes
"""
    outcome = await _run(code)

    assert outcome.status is ToolStatus.OK
    assert "refunded 1" in outcome.text
    assert "Order 101 does not exist" in outcome.text
    assert "type" in outcome.text


async def test_each_call_asks_for_its_own_approval_and_a_denial_is_an_exception():
    asked: list[ToolCall] = []

    def approve(request) -> Decision:
        asked.append(request.call)
        return Decision.ALLOW if request.call.arguments["order_id"] == 1 else Decision.DENY

    orders = Orders()
    code = """
await refund(order_id=1)
try:
    await refund(order_id=2)
except PermissionError as error:
    print(error)
"""
    outcome = await _run(
        code,
        plugins=[orders],
        approvals=Approvals(default=Decision.ASK, approver=approve),
    )

    assert outcome.status is ToolStatus.OK
    assert outcome.text == "refund: User declined this action"
    assert [(c.name, c.arguments["order_id"]) for c in asked] == [("refund", 1), ("refund", 2)]
    assert orders.refunded == [1]


async def test_a_rule_can_name_the_script_tool_itself():
    asked: list[str] = []

    def approve(request) -> Decision:
        asked.append(request.call.name)
        return Decision.DENY

    approvals = Approvals(
        default=Decision.ALLOW,
        rules=ApprovalRules(ask=[CodeMode.run_code]),
        approver=approve,
    )
    outcome = await _run("await refund(order_id=1)", approvals=approvals)

    assert outcome.status is ToolStatus.DENIED
    assert asked == ["run_code"]


async def test_a_failed_script_reports_the_effects_it_already_had():
    outcome = await _run("await track(order_id=1)\nawait refund(order_id=1)\n1 / 0")

    assert outcome.status is ToolStatus.ERROR
    assert outcome.text.endswith(
        "It had already made these tool calls:\n"
        "- refund(order_id=1): ok\n"
        "Check the current state before repeating any of them."
    )


async def test_a_call_that_is_not_awaited_fails_the_script():
    outcome = await _run("refund(order_id=9)\n'done'", plugins=[Orders(hang_on=9)])

    assert outcome.status is ToolStatus.ERROR
    assert "The script ended before these calls finished: refund. Await every call." in outcome.text
    assert "- refund(order_id=9): cancelled" in outcome.text


@pytest.mark.parametrize(
    ("limits", "code", "message"),
    [
        pytest.param(
            {"timeout_seconds": 0.2}, "while True: pass", "time limit exceeded", id="computing"
        ),
        pytest.param(
            {"timeout_seconds": 0.2},
            "import asyncio\nawait asyncio.sleep(60)",
            "sleep",
            id="sleeping",
        ),
        pytest.param(
            {"max_memory_bytes": 2_000_000},
            "data = []\nwhile True: data.append('x' * 100_000 + str(len(data)))",
            "memory",
            id="memory",
        ),
        pytest.param(
            {"max_calls": 2},
            "for number in range(5): await track(order_id=number)",
            "This script reached its limit of 2 tool calls",
            id="calls",
        ),
    ],
)
async def test_a_script_stops_at_its_limits(limits, code, message):
    outcome = await _run(code, code_mode=CodeMode(**limits))

    assert outcome.status is ToolStatus.ERROR
    assert message in outcome.text.lower() or message in outcome.text


async def test_waiting_for_an_approval_does_not_use_up_the_time_limit():
    async def approve(_request) -> Decision:
        await asyncio.sleep(0.6)
        return Decision.ALLOW

    outcome = await _run(
        "await refund(order_id=1)",
        code_mode=CodeMode(timeout_seconds=0.3),
        approvals=Approvals(default=Decision.ASK, approver=approve),
    )

    assert outcome.text == "refunded 1"


async def test_aborting_the_turn_stops_the_script():
    spinning = asyncio.Event()

    class Signal(Plugin):
        @tool
        async def report(self) -> None:
            spinning.set()

    agent, _ = _agent("await report()\nwhile True: pass", plugins=[Signal()])
    async with agent.session() as session:
        await session.submit("go")
        await asyncio.wait_for(spinning.wait(), WAIT_SECONDS)
        await session.abort()
        await asyncio.wait_for(session.wait_until_idle(), WAIT_SECONDS)
        (message,) = [m for m in session.messages if isinstance(m, ToolMessage)]

    assert message.status is ToolStatus.CANCELLED


async def _crash_and_resume(code: str, *, hang_on: int) -> tuple[Orders, Orders, ToolMessage]:
    store, crashing, reopened = CrashingStore(), Orders(hang_on=hang_on), Orders()
    agent = Agent(
        model=ScriptedModel([call("run_code", code=code)]),
        plugins=[crashing, CodeMode()],
        approvals=ALLOW,
    )
    async with agent.session(id="s", store=store) as session:
        await session.submit("go")
        await asyncio.wait_for(crashing.reached.wait(), WAIT_SECONDS)
        store.die()
    store.restart()
    agent = Agent(model=ScriptedModel(["done"]), plugins=[reopened, CodeMode()], approvals=ALLOW)
    async with agent.session(id="s", store=store) as session:
        await finish(session)
        (message,) = [m for m in session.messages if isinstance(m, ToolMessage)]
    return crashing, reopened, message


async def test_a_crash_after_an_effect_reports_it_instead_of_running_the_script_again():
    crashing, reopened, message = await _crash_and_resume(
        "await refund(order_id=1)\nawait refund(order_id=2)", hang_on=2
    )

    assert crashing.refunded == [1]
    assert reopened.refunded == []
    assert message.status is ToolStatus.UNKNOWN
    assert "- refund(order_id=1): ok\n- refund(order_id=2): unknown" in message.text


async def test_a_crash_before_any_effect_runs_the_script_again():
    _, reopened, message = await _crash_and_resume(
        "await track(order_id=3)\nawait refund(order_id=1)", hang_on=3
    )

    assert message.status is ToolStatus.OK
    assert message.text == "refunded 1"
    assert reopened.refunded == [1]


class Archive(Plugin):
    @tool(deferred=True, readonly=True, description="Find invoices in the archive.")
    def find_invoices(self, year: int) -> list[int]:
        return [year, year + 1]

    @tool(deferred=True, description="Delete an archived invoice.")
    def delete_invoice(self, number: int) -> str:
        return f"deleted {number}"


async def test_a_tool_search_answers_with_the_functions_it_found():
    model = ScriptedModel(
        [
            call("search_tools", queries=["archive invoices"]),
            call("run_code", code="await find_invoices(year=2024)"),
            "done",
        ]
    )
    agent = Agent(model=model, plugins=[Orders(), Archive(), ToolSearch(), CodeMode()])

    result = await agent.run("go")

    first, second, _ = model.requests
    assert _offered(first) == {"run_code", "search_tools"}
    assert {t.kind for t in own_tools(first.tools)} == {ToolKind.DISPATCH, ToolKind.FUNCTION}
    assert "find_invoices(*, year" not in _instructions(first)
    assert "2 functions, shown when you search for tools" in _instructions(first)
    found, used = [outcome.text for _, outcome in result.tool_calls]
    assert "async def find_invoices(*, year: int) -> list[int]" in found
    assert used == "[2024, 2025]"
    assert first.tools == second.tools


async def test_a_tool_search_still_reveals_a_direct_tool():
    model = ScriptedModel(
        [
            call("search_tools", queries=["archive invoices"]),
            call("delete_invoice", number=7),
            "done",
        ]
    )
    code_mode = CodeMode(direct=[Archive.delete_invoice])
    agent = Agent(model=model, plugins=[Archive(), ToolSearch(), code_mode], approvals=ALLOW)

    result = await agent.run("go")

    first, second, _ = model.requests
    assert _offered(first) == {"run_code", "search_tools", "delete_invoice"}
    assert first.tool_search is not None
    assert second.revealed_tools == ("delete_invoice",)
    found, deleted = [outcome.text for _, outcome in result.tool_calls]
    assert "async def find_invoices(" in found
    assert "async def delete_invoice(" not in found
    assert deleted == "deleted 7"


async def test_a_failing_command_returns_its_exit_code(tmp_path):
    code = """
result = await run_command(argv=["python", "-c", "import sys; print(5); sys.exit(3)"])
(result["returncode"], result["stdout"].strip())
"""
    outcome = await _run(code, plugins=[LocalWorkspace(tmp_path), ShellTools()])

    assert outcome.status is ToolStatus.OK
    assert outcome.text == '[3, "5"]'


async def test_a_script_delegates_to_subagents():
    child = ScriptedModel(["Finding"])
    outcome = await _run(
        "(await delegate(agent='review', task='Check A', fork=True))",
        plugins=[Subagents({"review": Agent(model=child)})],
    )

    assert outcome.status is ToolStatus.OK
    assert "Finding" in outcome.text
    texts = [m.text for m in child.requests[0].messages]
    assert "go" in texts
    assert texts[-1] == "Check A"


@pytest.mark.parametrize(("eager", "deferred"), [((), True), ((Archive.find_invoices,), False)])
@pytest.mark.parametrize(
    ("direct", "invocation"),
    [
        ((), ToolInvocation.SCRIPT),
        ((Archive.find_invoices,), ToolInvocation.DIRECT),
    ],
)
async def test_search_visibility_is_independent_of_invocation(eager, deferred, direct, invocation):
    model = ScriptedModel(["done"])
    agent = Agent(model=model, plugins=[Archive(), ToolSearch(eager=eager)])
    async with agent.session() as session:
        async with session.mount(CodeMode(direct=direct)):
            explanation = session.tools.explain(Archive.find_invoices)
            assert explanation.invocation is invocation
            assert session.tools["find_invoices"].deferred is deferred
            await session.run("go")
        assert session.tools.explain("find_invoices").invocation is ToolInvocation.DIRECT

    request = model.requests[0]
    assert ("find_invoices" in _offered(request)) == (invocation is ToolInvocation.DIRECT)
    assert ("async def find_invoices(" in _instructions(request)) == (
        invocation is ToolInvocation.SCRIPT and not deferred
    )
