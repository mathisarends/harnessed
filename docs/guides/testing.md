# Test an agent without a provider

`ScriptedModel` implements the same `Model` contract as a provider integration.
It records requests and accepts strings, complete responses, or sequences of
stream chunks. `call` and `reply` make ordinary tool rounds concise:

```python
from harnessed import Agent, Plugin, tool
from harnessed.testing import ScriptedModel, assert_tool_called, call, reply


class Calculator(Plugin):
    @tool(readonly=True)
    async def add(self, a: int, b: int) -> int:
        """Add two integers."""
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

`InMemoryFS` and `FakeShell` implement the backend protocols. Supply them through
`WorkspaceBackends` and install the same tool plugins as in production.

```python
from harnessed.plugins import FilesystemTools, ShellTools, WorkspaceBackends
from harnessed.testing import FakeShell, InMemoryFS

files = InMemoryFS({"project/notes.txt": "Remember this."})
commands = FakeShell({"pytest": "1 passed"})
agent = Agent(
    model=ScriptedModel([call("run_command", argv=["pytest"]), reply("Tests pass")]),
    plugins=[WorkspaceBackends(filesystem=files, shell=commands), FilesystemTools(), ShellTools()],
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
    files = InMemoryFS({"note.txt": "virtual"})
    async with harnessed_session(
        script=[call("read_file", path="note.txt"), reply("done")],
        plugins=[WorkspaceBackends(filesystem=files), FilesystemTools()],
    ) as session:
        result = await session.run("Read the note")
        assert assert_tool_called(result, "read_file")[1].content == "virtual"
```

The fixture also accepts an existing `Agent` as its first argument. Replaced
plugins contribute their instruction blocks like any other selected plugin. The
fixture accepts `instructions=` for caller text or an explicit document. Provider SDKs
and credentials are unnecessary for these tests. Configure pytest-asyncio as you
normally would for asynchronous tests; Harnessed does not change its settings.

## Conversation-state benchmarks

`uv run python -m scripts.benchmark_sessions` measures compacted conversations,
state round trips and repeated one-shot runs without a provider or retained model
requests. `scripts.benchmark_image_assets` measures active screenshot resources.
See [the workload and metrics](../benchmarks/sessions.md).
