# Test an agent without a provider

`ScriptedModel` implements the same `Model` contract as a provider integration.
It records requests and accepts strings, complete responses, or sequences of
stream chunks. `call` and `reply` make ordinary tool rounds concise:

```python
from harnessed import Agent, Plugin, tool
from harnessed.testing import ScriptedModel, assert_tool_called, call, reply


class Calculator(Plugin):
    @tool(readonly=True, description="Add two integers.")
    async def add(self, a: int, b: int) -> int:
        return a + b


async def check_calculator():
    model = ScriptedModel([call("add", a=19, b=23), reply("42")])
    result = await Agent(model=model, plugins=[Calculator()]).run("Add 19 and 23")
    assert result.text == "42"
    assert_tool_called(result, "add", a=19, b=23)
    assert model.requests[1].messages[-1].text == "42"
```

`assert_tool_called` returns the matching `(ToolCall, ToolResult)` pair. Supplied
arguments are matched structurally, including nested JSON lists and objects.

`ScriptedModel` answers like a provider that honors `ModelRequest.tool_requirement`.
A scripted response that breaks the requirement of its request, such as text
where a tool call is required, fails the request with `ScriptMismatch`. Running
out of responses raises `ScriptExhausted`. `CallbackModel` leaves the requirement
to its callback. See [requiring a tool](tools.md#require-a-tool-for-the-next-step).

For cancellation, concurrency and controlled failures, `CallbackModel(chunks)`
accepts an asynchronous chunk-generator function. It implements both `request`
and the managed `stream` context, records requests, and closes the generator when
the consumer exits or cancels. For example:

```python
import asyncio

from harnessed.models import ModelChunk
from harnessed.testing import CallbackModel

started, release = asyncio.Event(), asyncio.Event()


async def chunks(request):
    started.set()
    await release.wait()
    yield ModelChunk(text="Finished.")


model = CallbackModel(chunks)
```

`ExtractiveSummarizer` is an explicitly selected offline fake for compaction tests.
Pass it as `Compaction(summarizer=ExtractiveSummarizer(), ...)`. Production defaults
summarize through the session model; installing the testing package changes no policy.

## Replace feature backends

For one plugin activation, `mount_plugin(recipe, services=(Service(Contract, fake),))`
is an async context manager yielding the concrete typed active instance. It supplies
a tool registry and owns cleanup on success, errors and cancellation, without an
agent, model or prompt-provider evaluation. See the
[plugin example](plugins.md#test-one-activation-without-an-agent). Test direct tool
calls on this instance: recipes expose declarations, while their runtime values
and tool execution are unavailable.

## Observable backend fakes

`InMemoryFilesystem` and `FakeShell` implement the backend protocols. Supply them through
`CustomWorkspace` and install the same tool plugins as in production.

```python
from harnessed.plugins import CustomWorkspace, FileTools, ShellTools
from harnessed.testing import FakeShell, InMemoryFilesystem

files = InMemoryFilesystem({"project/notes.txt": "Remember this."})
commands = FakeShell({"pytest": "1 passed"})
agent = Agent(
    model=ScriptedModel([call("run_command", argv=["pytest"]), reply("Tests pass")]),
    plugins=[CustomWorkspace(filesystem=files, shell=commands), FileTools(), ShellTools()],
)
```

Inspect `files.files` and `commands.calls` to assert side effects. An unconfigured
fake command fails; it never launches a subprocess. Conversation snapshots support
JSON round trips without a storage backend; assert their imported context and
resource contents directly.

## Opt into the pytest fixture

Add this to the test project's `conftest.py`:

```python
pytest_plugins = ["harnessed.testing.pytest_plugin"]
```

The fixture opens a real session with a scripted model. Extra plugins replace
matching slots in an existing agent configuration:

```python
async def test_workspace(harnessed_session):
    files = InMemoryFilesystem({"note.txt": "virtual"})
    async with harnessed_session(
        script=[call("read_file", path="note.txt"), reply("done")],
        plugins=[CustomWorkspace(filesystem=files), FileTools()],
    ) as session:
        result = await session.run("Read the note")
        assert assert_tool_called(result, "read_file")[1].content == "virtual"
```

The fixture also accepts an existing `Agent` as its first argument. Replaced
plugins contribute their instruction blocks like any other selected plugin. The
fixture accepts `instructions=` for caller text or an explicit document. Provider SDKs
and credentials are unnecessary for these tests. Configure pytest-asyncio as you
normally would for asynchronous tests; Harnessed does not change its settings.

## Test a custom loop

Inherit `LoopContract` to run five offline tests against the installed SDK.
Install `pytest` and `pytest-asyncio` as test dependencies and save this in
`tests/test_my_loop.py` in your package.

```python
import pytest

from harnessed.testing.contracts import LoopContract
from my_package import MyLoop


@pytest.mark.asyncio
class TestMyLoop(LoopContract):
    def create_loop(self) -> MyLoop:
        return MyLoop()
```

Run `python -m pytest tests/test_my_loop.py`. The class mark works in strict
mode. With `asyncio_mode = "auto"` you can omit the mark and the pytest import.
The suite needs no fixture registration. Each test calls `create_loop()` for a
fresh recipe and opens a real session with an offline model.

The tests assume the loop accepts ordinary text, can answer it and can run a
tool step. For a loop that filters these inputs or never requests a model,
write tests with inputs and outcomes specific to that loop.

| Scenario | What the test checks |
| --- | --- |
| Two turns | Each input gets its own start, steps and end. The first input's step override expires before the second turn. |
| Repeated tool calls | The model gets at most two requests. A loop can finish after the first tool result. |
| Policy rejection | A `PreStep` rejection ends the turn once without a model request. |
| Cancellation | Cancelling a blocked request closes its stream, returns `ABORTED` and lets the queued run finish. |
| Recovery | [Reopening a paused turn](sessions.md#persist-a-deliberate-pause) preserves its identity and counts the step already spent. |

The runtime enforces the step limit and rejects an open turn when
`run_turn()` returns. Your loop decides when to finish. If `turn.step()` returns
`None`, the runtime has already ended the turn. Return immediately to avoid a
second `turn.end()`. On recovery, check `turn.ended` and `turn.steps` after
`turn.start()`, as in the [one-step loop](plugins.md#write-your-own-loop).

## Conversation-state benchmarks

`uv run python -m scripts.benchmark_sessions` measures compacted conversations,
state round trips and repeated one-shot runs without a provider or retained model
requests. `scripts.benchmark_image_assets` measures active screenshot resources.
See [the workload and metrics](../benchmarks/sessions.md).
