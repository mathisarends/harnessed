# Code mode

With `CodeMode` the model writes one Python script that calls several tools, instead
of one tool call after the other. The script can loop over results, filter them and
run calls at the same time. Only what it prints or returns enters the conversation.

Scripts run in [Monty](https://github.com/pydantic/monty), a Python interpreter without
access to your computer:

```bash
uv add 'harnessed[code-mode]'
```

## Give an agent code mode

Add `CodeMode()` to the plugins. The tools need no changes:

```python
from harnessed import Agent, Plugin, tool
from harnessed.plugins.code_mode import CodeMode


class Orders(Plugin):
    @tool(readonly=True, parallel=True, description="List the open orders.")
    async def list_orders(self) -> list[Order]:
        return await shop.open_orders()

    @tool(description="Refund one order in full.")
    async def refund(self, order_id: int) -> str:
        return await shop.refund(order_id)


agent = Agent(model="openai:gpt-5", plugins=[Orders(), CodeMode()])
```

`Order` stands for a Pydantic model and `shop` for your own client. The model now has
one tool, `run_code`, and can answer "refund every order above 100 euros" with:

```python
import asyncio

large = [order for order in await list_orders() if order["total"] > 100]
await asyncio.gather(*[refund(order_id=order["id"]) for order in large])
```

Every tool of the agent becomes a function: tools of plugins, of [MCP servers](mcp.md)
and of [subagents](subagents.md), also those that change something. The tools that
load [skills](skills.md) stay as they are.

## What the model sees

The system prompt lists the functions by plugin, with the types of their arguments and
results:

```text
## Orders
async def list_orders() -> list[Order]  # List the open orders.
async def refund(*, order_id: int) -> str  # Refund one order in full.
class Order(TypedDict): id: int; total: float
```

Scripts are as good as these lines. Annotate what a tool returns, with a Pydantic
model, a dataclass or a `TypedDict`. A tool without a return annotation shows `Any`,
and an MCP tool without an output schema shows `str`.

When a plugin is mounted later, only its group is added to the conversation, so the
[cached prompt](prompt-caching.md) stays valid.

## Keep tools direct

Name the tools the model should call without a script, with the selectors that
[`ToolSearch(eager=...)`](tool-search.md#choosing-eager-tools) accepts:

```python
from harnessed.plugins import ShellTools

CodeMode(direct=[ShellTools.run_command])
```

`ToolSearch(eager=[...])` controls when the model sees the schema or signature.
`CodeMode(direct=[...])` controls how it calls the tool. A script function can be
eager and a direct tool can require a search. For an available tool,
`session.tools.explain(name).invocation` reports `ToolInvocation.DIRECT` or
`ToolInvocation.SCRIPT` from `harnessed.tools`. Inspect
`session.tools[name].deferred` separately. These are session defaults before
request-specific overrides.

Keep a tool direct if it returns images, because scripts only receive text and data.
A direct tool is not available inside scripts.

## Approvals and failures

Running a script needs no approval of its own. Each call inside it passes the same
[approval rules](approvals.md) and hooks as a direct call, and the script waits for the
answer. A rule that names `run_code` still applies to the script itself.

A denied call raises `PermissionError` in the script, a failed one `RuntimeError` and
one with wrong arguments `TypeError`. The script can catch them. If it fails, times
out or is cancelled, the model learns which changes were already made:

```text
It had already made these tool calls:
- refund(order_id=1): ok
Check the current state before repeating any of them.
```

After a crash, a resumed session runs the script again only if every tool it had
started is `readonly` or `idempotent`. Otherwise the model receives this report.

## Limits

| Argument | Default | Limits |
| --- | --- | --- |
| `timeout_seconds` | 30 | Computing time and, separately, time spent in `asyncio.sleep`; waiting for tools and approvals is free |
| `max_calls` | 100 | Tool calls per script |
| `max_memory_bytes` | 128,000,000 | Memory of the script |
| `max_catalog_chars` | 24,000 | Signatures in the system prompt |

Scripts have no files, network, environment variables or installed packages. They reach
the outside only through your tools. Variables do not survive from one script to the
next. The output of a script follows the [output limit](output.md) of every tool.

## Large tool sets

Signatures beyond `max_catalog_chars` are left out and listed by name. The model prints
one with `print(signature("name"))`.

Combine `CodeMode()` with [`ToolSearch()`](tool-search.md) if there are too many tools
even for that. The prompt then only counts the deferred functions, and `search_tools`
answers with the signatures it found.

## Follow a script

The calls of a script appear as ordinary [tool events](events.md#tool-lifecycle) whose
`parent_call_id` is the ID of the `run_code` call. They are not part of the message
history or of `RunResult.tool_calls`; find them in `RunResult.events`.

## Call tools from your own tool

`CodeMode` builds on an operation that every tool can use:

```python
from harnessed import Inject, Plugin, ToolContext, tool


class Reports(Plugin):
    @tool(description="Refund an order and return the receipt.")
    async def refund_with_receipt(self, order_id: int, *, context: Inject[ToolContext]) -> str:
        refund = await context.call_tool("refund", {"order_id": order_id})
        if refund.is_error:
            return f"No refund: {refund.text}"
        receipt = await context.call_tool("print_receipt", {"order_id": order_id})
        return receipt.text
```

The called tool passes its approvals, hooks and [scheduling](tools.md#cancellation-and-parallel-work)
rules. Direct and nested calls share the step?s parallelism limit and resource keys.

While waiting for children, a caller lends its slot and releases its resource keys.
`call_tool` returns the complete reviewed result, including failures and denials.
Execution and completion events retain bounded copies under the called tool?s output limit.
The time it takes does not count towards the timeout of the calling tool, and calls
that are still running when the calling tool ends are cancelled.
