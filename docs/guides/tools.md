# Tools and hooks

Declare public tools as `@tool` methods on a `Plugin`. Method names, explicit
descriptions and annotations supply their names, model instructions and strict
argument schemas. A docstring is the fallback when no description is supplied.
Python tools use this declaration path, including tools mounted at runtime:

```python
from harnessed import Plugin, needs, tool
from my_application import Database


class Lookups(Plugin):
    database = needs(Database)

    @tool(readonly=True, description="Find one record by its exact key.")
    async def lookup(self, key: str) -> str:
        """Read through the plugin's required database service."""
        return await self.database.lookup(key)


# plugins=[Lookups()] initially, or await session.mount(Lookups()) at runtime.
```

`description="..."` is sent to the model without replacing the Python docstring,
so developer documentation can describe implementation details independently.
`description=None` (the default) uses `inspect.getdoc` as a fallback; a missing
docstring produces an empty description. An explicit `description=""` suppresses
the description rather than falling back. Parameter descriptions stay in
`Annotated[..., Field(description="...")]` or `parameter_fields` metadata.

`needs` controls the plugin's lifetime. Removing Database disposes its tools;
restoring the service restarts the plugin. `Inject` resolves per-call services
and keeps those arguments out of the model's schema. Related tools, hooks,
configuration and cleanup belong to the same class.

`Scope`, `Bundle` and `Session` do not provide separate tool decorators or
function-list registration. Functional kernel plugins remain useful for services
and hooks. Kernel consumers use `harnessed.kernel.Scope` without importing
Pydantic or the agent runtime.

[MCP](mcp.md) is the schema-defined remote integration. It registers external
definitions through `ToolRegistry.register_external(definition, handler, *,
owner, spec=None)`. The typed asynchronous handler receives JSON arguments and
a `ToolContext`, validates its external schema and returns `ToolResult`. Core
owns registrations and uses the same availability, scheduling, approval and
execution pipeline as Python tools; it has no MCP or JSON Schema dependency.

## Tool display and integration metadata

The native decorator accepts display options inspired by FastMCP without requiring
the MCP extra. The `name`, `description`, `when` and `timeout_seconds` options keep
their normal execution behavior.

```python
from harnessed import Plugin, tool
from harnessed.tools import ToolAnnotations, ToolIcon, ToolPresentation


class Documents(Plugin):
    @tool(
        presentation=ToolPresentation(
            title="Search documents",
            tags={"documents", "search"},
            icons=(ToolIcon("https://example.com/search.svg", mime_type="image/svg+xml"),),
            annotations=ToolAnnotations(idempotent_hint=True, open_world_hint=False),
            meta={"ui": {"category": "workspace"}},
        ),
        readonly=True,
    )
    async def search(self, query: str) -> str:
        """Find documents matching the query."""
        return f"Matches for {query}"
```

| ToolPresentation field | Meaning |
| --- | --- |
| `title: str \| None` | An optional human-readable display title. |
| `tags: Iterable[str]` | Nonempty labels for application grouping and filtering. |
| `icons: Iterable[ToolIcon]` | Icon sources, optional MIME types, sizes and light/dark themes. Harnessed does not fetch them. |
| `annotations: ToolAnnotations \| None` | Optional `read_only_hint`, `destructive_hint`, `idempotent_hint` and `open_world_hint` booleans. |
| `meta: JSONMapping \| None` | JSON metadata for application integrations. |

Hooks read the captured values through `event.tool.presentation: ToolPresentation`.
Tags become a `frozenset`, icons a tuple and JSON metadata is copied and deeply
frozen at declaration. A prepared call retains its original presentation across
registration replacement. These values stay process-local: they do not change
model tool definitions, argument schemas or persisted events. MCP tools populate
the same presentation from their remote catalog, including FastMCP tags.

Annotations describe behavior; they never grant permissions. Only `readonly=True`
and the application's approval policy control local authorization. Use `metadata=`
for typed Python application values, and `presentation.meta` for JSON integration data.
Synchronous tools continue to run in worker threads; async tools run on the event loop.

## Pydantic parameter objects

Use `@tool(params=SearchParams)` to receive all model-supplied arguments as one
validated Pydantic object. Its fields form the tool's top-level JSON schema:

```python
from pydantic import BaseModel, Field

from harnessed import Inject, Plugin, tool
from my_application import CatalogClient


class SearchParams(BaseModel):
    query: str = Field(description="Text to search for")
    limit: int = Field(default=5, ge=1, le=20)


class CatalogTools(Plugin):
    @tool(description="Search the catalog", params=SearchParams, readonly=True)
    async def search(self, params: SearchParams, *, client: Inject[CatalogClient]) -> str:
        return await client.search(params.query, limit=params.limit)
```

The model sends `{"query": "keyboard"}`; the method receives
`SearchParams(query="keyboard", limit=5)`. Field descriptions, constraints,
aliases, default factories and model validators come from `SearchParams`.
Validation is strict and rejects unknown inputs before invocation, including when
the parameter model's configuration would otherwise ignore or allow extra fields.
Other validation settings, including validation of field defaults, follow the model.

The method must declare exactly one non-injected parameter, annotated with the
same model class; its Python name is arbitrary and it may be keyword-only. Put
defaults on the model's fields rather than on that method parameter. Injected
services and `Inject[ToolContext]` remain separate and hidden from the
schema. `params` requires a `BaseModel` subclass and does not accept `RootModel`.
It cannot be combined with `parameter_fields`; declare field metadata on the
parameter model instead.

Without `params=...`, each non-injected Python parameter still forms its own
schema property. For example, `search(self, params: SearchParams)` with plain
`@tool` expects `{"params": {"query": "keyboard"}}`.
Scripted calls use the same top-level arguments:
`call(CatalogTools.search, query="keyboard")`.

## Compose tool capabilities

Group tools that applications select together in one plugin. If dragging is
optional, declare it on a separate plugin and list it where it is needed.

```python
agent = Agent(plugins=[PointerControls()])
agent_with_drag = Agent(plugins=[PointerControls(), PointerDrag()])
```

Here `PointerControls` declares click and move, and `PointerDrag` declares drag.
Both plugins can use the same pointer service. A plugin author can also expose a
configuration option that the tool's `when` condition reads.

## Conditional tools

`@tool(when=...)` takes a synchronous predicate that decides whether this
activation offers the tool. It runs once, after plugin setup and service
binding. A false result keeps the tool out of model requests and `session.tools`,
and a call to it returns `ToolResult.unavailable(...)` before policy and approval.
A method whose first parameter is `self` binds to the mounted plugin, so it can
read the plugin's configuration. The method may be private:

```python
from harnessed import Plugin, PluginConfig, tool


class FilesConfig(PluginConfig):
    readonly: bool = False


class Files(Plugin[FilesConfig]):
    def _writable(self) -> bool:
        return not self.config.readonly

    @tool(when=_writable)
    async def write_file(self, path: str, text: str) -> str: ...
```

A plain function can also serve as the condition. Its parameters must use
`Inject[T]` and never reach the model's tool schema. A required service missing
from the plugin's scope makes the condition false; an optional injection receives
None. Declare `needs` or `observes` for a service the condition reads: a restart
of the plugin evaluates the condition again, while mutating a service's data does
not. Conditions cannot depend on model arguments or per-call `ToolContext`. Async
predicates are rejected, and a non-bool result or an exception fails the
activation. Without `when`, the tool is always offered.

The tool keeps its name while disabled, so another registration still needs
`override=True`. A disabled override does not expose an older tool with the same
name. Prepared calls keep their original binding and never follow a restarted or
replaced registration.

Because the condition holds for the whole activation, the tool catalog stays
stable between steps and the request's cached prefix survives. For state that
changes during a session, keep the tool declared and refuse the call with a
`ToolError` that tells the model what to do first:

```python
from dataclasses import dataclass

from harnessed import Plugin, ToolError, needs, tool


@dataclass
class PointerState:
    has_snapshot: bool = False


class PointerTools(Plugin):
    state = needs(PointerState)

    @tool
    async def click_at(self, x: float, y: float) -> str:
        if not self.state.has_snapshot:
            raise ToolError("Call observe first; there is no snapshot to click on.")
        ...  # Dispatch through the application's browser backend.
```

`PrepareRequest` can still filter model-facing tools per step; that alone does
not prevent execution, and it changes the request's `tools` and therefore its
cached prefix. `ToolPolicy` remains the authorization and approval mechanism. To
keep a schema out of the context until the model needs it, declare the tool with
`deferred=True` and use [tool search](tool-search.md). To make the next step call
one tool, see [require a tool for the next step](#require-a-tool-for-the-next-step).
See the [offline conditional tools example](https://github.com/mathisarends/harnessed/blob/main/examples/plugin_authoring/04_conditional_tools.py).

## Require a tool for the next step

Some steps must begin with a particular tool, such as a note of what the agent
observes before it decides how to act. If the note and the action arrive in one
response, the model has usually decided already, and the note only justifies the
decision afterwards.

Two hooks cover this, and a plugin uses both:

| | `ToolRequirement` in `PrepareRequest` | `Denial` in `ToolPolicy` |
| --- | --- | --- |
| Effect | Asks the provider to force the call in this request | Refuses an early call and tells the model why |
| Holds | Where the provider can force a call | For every model |
| Cost | None | One more step per refused call |

```python
from dataclasses import replace

from harnessed import Decision, Plugin, PluginState, hook, tool
from harnessed.hooks import Denial, Next, PrepareRequest, ToolPolicy
from harnessed.models import ModelRequest, ToolRequirement
from harnessed.tools import tool_name


class Screen(Plugin):
    unread = PluginState[bool](lambda: True)

    @tool
    async def read_screen(self, notes: str) -> str:
        """Record what the current screen shows before acting on it."""
        self.unread = False
        return "Noted."

    @tool
    async def click(self, target: str) -> str:
        self.unread = True  # The click may open a new screen.
        return f"Clicked {target}."

    @hook(PrepareRequest)
    async def _read_first(self, event: PrepareRequest, next_: Next[ModelRequest]) -> ModelRequest:
        request = await next_()
        if not self.unread:
            return request
        requirement = ToolRequirement.tool(tool_name(Screen.read_screen))
        return replace(request, tool_requirement=requirement)

    @hook(ToolPolicy)
    async def _refuse_unread(
        self, event: ToolPolicy, next_: Next[Decision | Denial]
    ) -> Decision | Denial:
        if self.unread and not event.matches(Screen.read_screen):
            return Denial("Read the current screen with read_screen first.")
        return await next_()
```

With a provider that can force a call, the model calls `read_screen` in the step
after each click and the policy never refuses anything. Claude Opus 5.5, Claude
Sonnet 5.5 and Claude Fable 5.1 and later cannot force a call, nor can older
Claude models with extended thinking. When PydanticAI or the provider rejects
the request for that reason, the PydanticAI adapter sends it again without the
requirement and logs a warning. If the model calls `click` first, the policy
refuses it, the model reads the reason and calls `read_screen` in the next step.
The policy also covers a custom `Model` or a provider that ignores the
requirement.

### Requirements

`ModelRequest.tool_requirement` defaults to `ToolRequirement.auto()`:

| Requirement | The response |
| --- | --- |
| `ToolRequirement.auto()` | is left to the model |
| `ToolRequirement.any_tool()` | calls one of the request's tools; no text and no final answer of an output type |
| `ToolRequirement.no_tool()` | calls no tool; text or the final answer of an output type |
| `ToolRequirement.tool(name)` | calls the named tool |

`replace()` raises `ValueError` when the named tool is not among
`request.tools`, or when `any_tool()` meets a request without tools.
Reserved summaries from `FinalStepPolicy.SUMMARIZE` and `BudgetHints` override
the requirement with `ToolRequirement.no_tool()`. Even if a provider returns
a call, the runtime skips it before tool policy or execution.

### Prompt caching

Keep application tool definitions and their order stable across steps.
Use `request.tool_requirement` to change which calls the model may make.
Budget reminders and final instructions go at the end of the request.
The final request asks for text, so an output schema or the synthetic
`final_answer` tool can still change the prefix.

[OpenAI](https://developers.openai.com/api/docs/guides/prompt-caching)
recommends keeping tool definitions and using `tool_choice="none"` to
disable calls. On [Anthropic](https://platform.claude.com/docs/en/build-with-claude/prompt-caching),
changing `tool_choice` preserves cache eligibility for tools and the system
prompt, but invalidates the message cache.

### Denial reasons

A `ToolPolicy` hook returns `Decision.ALLOW`, `Decision.ASK`, `Decision.HUMAN`, `Decision.DENY` or a
`Denial`. The reason of a `Denial` becomes the content of the denied tool result,
and `Tool.PolicyAppliedEvent.reason` records it. `Decision.DENY` still answers
`"Denied by policy"`. A handler that awaits `next_()` receives either form of a
denial, so annotate it with `Next[Decision | Denial]`.

### Tests

`ScriptedModel` checks each scripted response against the requirement of the
request it answers. A script that calls `click` while `read_screen` is required
fails the request with `ScriptMismatch` from `harnessed.testing`.

## Conditional parameters

Attach `ToolParameter` to an individual signature parameter with `Annotated`.
No policy service is required: a synchronous instance method can read the
plugin's own configuration.

```python
from typing import Annotated

from pydantic import Field

from harnessed import Plugin, PluginConfig, tool
from harnessed.tools import ToolParameter


class SearchConfig(PluginConfig):
    archives: bool = False


class Search(Plugin[SearchConfig]):
    def supports_archives(self) -> bool:
        return self.config.archives

    @tool
    def search(
        self,
        query: str,
        *,
        include_archived: Annotated[
            bool,
            Field(description="Include archived records."),
            ToolParameter(when=supports_archives),
        ] = False,
    ) -> str:
        return f"Results for {query}; include_archived={include_archived}"


search = Search(config=SearchConfig(archives=False))
```

When disabled, the property and its `required` entry are absent from both
`session.tools` and model requests. Explicit input is rejected before the callback
runs, even `include_archived=False`. Omission uses the declared default through
the existing argument validation, including default constraints and per-call
`Field(default_factory=...)` behavior. Invalid defaults still fail validation
before invocation. Every conditional parameter must have a usable default;
missing/required defaults fail registration even if the condition is currently true.
The callback signature, `Field` metadata and unrelated arguments stay intact.
Reusable `Annotated` aliases, including `type Alias = Annotated[...]`, are supported.

For a capability shared by several plugins, predicates can use `Inject[T]` to
read an existing application service. A dedicated policy class is optional.
Harnessed does not discover other plugin classes or add implicit lifetime
dependencies. Declare `needs`/`observes` explicitly to rebuild the activation
when the service changes. As with `@tool(when=...)`, missing required predicate
services produce false; optional injections receive None. Invalid signatures,
async predicates/results, exceptions and non-bool returns fail activation.

Parameter conditions follow the same timing as whole-tool conditions: they are
evaluated **once per registration**, after plugin setup and service binding.
Dependency restarts evaluate them again with fresh mounted state. Mutating a
service's data or entering a child call scope does not alter an existing
parameter contract. Prepared calls retain their registration and never follow
replacements. Predicate bodies should be fast and side-effect-free.

Disabled argument names remain reserved against tool and registry-wide envelope
fields, including aliases: an envelope cannot consume or reintroduce a disabled
argument. Unrelated call envelopes continue to work.

This initial API supports signature-derived Python arguments. `params=Model`
rejects `ToolParameter` on its parameter or model fields, including nested models;
it does not rebuild Pydantic models and risk dropping validators or alias/default
behavior. Keep ordinary `params` models unchanged, or use signature arguments for
conditional fields. Conditions belong on the parameter's outer `Annotated`
metadata, rather than inside a container element or an injected parameter.

The scripted `call(Tools.method, ...)` helper validates declared value types but
cannot evaluate conditions without a mount. For conditional tools it preserves
the supplied wire arguments, including omitted defaults; the active registry
enforces availability.
See the [offline conditional parameters example](https://github.com/mathisarends/harnessed/blob/main/examples/plugin_authoring/05_conditional_parameters.py).

## Parameter choices

`ToolParameter(choices=...)` closes a `str` parameter to a set of values. Use it
for values that are known only while the session runs, such as the records a
search returned or the controls a page shows. For a set you know when you write
the code, a `Literal` or an `Enum` gives you static checking as well.

```python
from collections.abc import Mapping
from typing import Annotated

from pydantic import Field

from harnessed import Plugin, tool
from harnessed.tools import ToolParameter


class Inbox(Plugin):
    def __init__(self, unread: dict[str, str]) -> None:
        super().__init__()
        self.unread = unread

    def archivable(self) -> Mapping[str, str]:
        """Each unread message by its ID, described by its subject."""
        return self.unread

    @tool
    def archive(
        self,
        message: Annotated[
            str, Field(description="The message to archive."), ToolParameter(choices=archivable)
        ],
    ) -> str:
        """Archive one unread message."""
        subject = self.unread.pop(message)
        return f"Archived {subject!r}."
```

`choices` takes one of three forms:

| Form | Example | The model sees |
| --- | --- | --- |
| Sequence of values | `["north", "south"]` | An enumeration of the values |
| Mapping from value to description | `{"m1": "Invoice for March"}` | Each value with its description |
| Plugin method returning either | `choices=archivable` | The set the method returns for this request |

A method follows the rules of a `when` condition: it is synchronous, an
unbound instance method is bound to the tool's plugin, and its other parameters
use `Inject[T]`. It cannot depend on the per-call `ToolContext`. A tool whose
choices method misses a required service is unavailable, as a tool with a
missing injected service is.

Harnessed reads the method at three points:

1. **For every model request.** The request's schema lists the current values,
   so `session.tools` and the model see the same set.
2. **Before the approval policy.** A call with another value returns an error
   result, and no approval is requested for it.
3. **Before the tool runs.** A value that was offered can have left the set
   since, for example after an earlier call of the same response.

The tool never receives a value outside the current set. Keep the method fast
and free of side effects, and return a snapshot the plugin already holds. A
return value of another shape raises `TypeError` while the request is built.

A parameter without values has nothing to offer. A required one takes the whole
tool out of the request, and `session.tools.explain()` reports it as disabled.
One with a default leaves the schema, and the tool is called without it.

The parameter is annotated `str`, or `str | None` with a default so the model
can leave it out. Other types fail registration. A marker with only `choices`
needs no default. Combined with `when`, the parameter needs one as before,
and a disabled parameter's choices are not read. Like `when`, `choices`
supports signature-derived arguments and not `params=Model`.

A set that changes between steps changes the request's `tools` and therefore
its cached prefix, unlike a `when` condition, which holds for the activation. A
[decision model](models.md#decision-models) asks such a parameter as a pick-one
question, which lets it use tools whose arguments depend on the current state.
See the [offline parameter choices example](https://github.com/mathisarends/harnessed/blob/main/examples/plugin_authoring/19_parameter_choices.py).

## Per-call state

```python
from harnessed import Inject, Plugin, ToolContext, tool


class Worker(Plugin):
    @tool
    def process(self, path: str, *, call: Inject[ToolContext]) -> str:
        if call.cancelled:
            return "Stopped before processing."
        return process_file(path, cancellation=call.signal)
```

`Inject[ToolContext]` is required to mark the context as framework-provided;
unmarked `ToolContext` parameters fail tool registration. Its signal, progress,
call and live conversation state belong
to this call. It does not expose the model driver. Normal service arguments use
`Inject[T]` for deliberately call-scoped resolution; an unmarked application
parameter always belongs to the model. Plugin-owned service bindings normally use
`needs(T)` or `observes(T)` fields instead.

### Explain unavailable tools

`session.tools` remains a mapping of definitions currently visible to the model.
`session.tools.explain("lookup")` also inspects a registered tool hidden from that
mapping. It returns a frozen `ToolExplanation` with `name`, `availability`,
`definition` and `missing_services`. Import `ToolExplanation` and `ToolAvailability`
from `harnessed.tools`. Pass a decorated method such as
`session.tools.explain(Lookups.lookup)` to inspect that declaration. A bound
method selects its plugin instance or recipe. A method hidden by a different
override reports `NOT_REGISTERED`. Looking up the wire name reports the current
override.

`ToolAvailability` distinguishes `AVAILABLE`, `MISSING_SERVICES`, `DISABLED` and
`NOT_REGISTERED`. Missing services the tool itself injects are reported by their
original class or named key. Optional injections do not block availability.
Session-provided `Inject[ToolContext]` is available without a plugin lifetime
requirement. A tool whose `when` condition was false for its activation, or whose
external source such as an MCP connection has closed, reports `DISABLED`.

Explanations inspect the current overriding registration and never fall back to an
older tool. A waiting plugin has not registered its tools, so its tool
names report `NOT_REGISTERED`; use startup dependency errors for that composition.
Snapshots retain their values as providers change. An available tool still needs
normal policy and approval checks to execute.

## Ask for approval inside a tool

A tool that discovers a risky step mid-call asks with `await context.approve(reason)`.
The durable request uses the session approval flow with scope `"tool-call"`.
A matching grant or automatic reviewer may answer it. Use
`await context.approve(reason, human=True)` to require a fresh answer from
the trusted application approver or a live UI. See
[human confirmation](approvals.md#combine-automatic-review-and-human-confirmation).
It returns True for an allowed request, including a remembered grant, and raises `ApprovalUnavailable` when nobody
can answer.

```python
from harnessed import Inject, Plugin, ToolContext, tool


class WorkspaceTools(Plugin):
    @tool
    async def cleanup(self, *, context: Inject[ToolContext]) -> str:
        if not await context.approve("Delete 3 generated files?"):
            return "Kept the files."
        # Perform the approved deletion here.
        return "Deletion approved."
```

The framework supplies `context` by its `Inject[ToolContext]` annotation; it is not a
model argument. `cleanup` is the tool, and `context.approve()` is a helper that
uses the session's approval flow. If the tool owns its confirmation in this way,
allow the outer tool call with `Approvals(allow=[WorkspaceTools.cleanup])` to avoid
also asking before the tool starts.

`Approvals(timeout_seconds=...)` sets the response timeout for these questions too.
`context.approve(reason, timeout_seconds=30)` replaces it for one question; omission or
`None` inherits it. The finite positive override may be shorter or longer than
the default. Approval waits do not consume the asking task's tool execution
budget. [Approval response timeouts](approvals.md#response-timeouts) describe
expiration, cancellation and the lower-level `session.approvals.request()` API.

Free-text clarifying questions are not a tool API. Let the model end its turn with
the question; the user's answer arrives as the next run.

## Cancellation and parallel work

Each finished invocation writes and flushes a `tool.execution.finished` receipt
before waiting for ordered result review. The receipt contains unreviewed output in
the audit log; it is not a model-visible result. `Tool.CallFinishedEvent`
(`tool.call.finished`) commits the reviewed and limited result in model order,
once for both history and the UI stream. There is no separate completion event.
If execution finished but review did not, recovery retains the receipt and returns
an explicit interrupted-review error without exposing raw output or repeating the
action. Audit consumers must treat execution receipts as unreviewed data.
Receipt text respects the tool's configured output limit, including truncation
metadata; review hooks and ToolOutputPreview still receive the complete execution result.
Execution and reviewed-result checkpoints drain their write and flush on cancellation,
even if another append holds the log lock. Event observers run after that checkpoint
and remain cancellable.

`@tool(timeout_seconds=120)` gives a tool an execution deadline in seconds. A finite,
positive value overrides `ReActLoop(tool_timeout_seconds=...)`; omission or `None` inherits
that default.

For an instance-dependent deadline, pass a synchronous resolver receiving the mounted
plugin. It runs once per activation, after `setup`; the registration captures its
validated result. Removing and reactivating the plugin evaluates it again. Return
`None` to inherit the loop default. Resolvers apply to Python methods on mounted
plugins; schema-defined external tools use a numeric timeout.

```python
import asyncio

from harnessed import Plugin, tool


class LongRunningWork(Plugin):
    def __init__(self, *, wait_seconds: float = 900) -> None:
        super().__init__()
        self.wait_seconds = wait_seconds

    def _tool_timeout(self) -> float:
        return self.wait_seconds + 60

    @tool(timeout_seconds=_tool_timeout)
    async def wait_for_result(self) -> str:
        await asyncio.sleep(self.wait_seconds)
        return "Wait completed"
```

Async tools receive task cancellation on abort or timeout. Put resource cleanup
in `finally`. Synchronous tools run in a worker thread: Python cannot forcibly
stop a running thread. Long synchronous operations must poll `call.cancelled`
or pass `call.signal` to an operation that cooperates. Abort waits for the worker
to finish before releasing its resources or closing the session.

Shell commands use their requested timeout or `Shell(timeout_seconds=...)` default, up to
`max_timeout_seconds` (at most 600 seconds). The shell tool explicitly overrides the generic
`ReActLoop(tool_timeout_seconds=...)` deadline so longer commands can complete.
Its argument schema and runtime validation both advertise the configured `max_timeout_seconds`.

Background execution is an opt-in capability. `Shell(background=True)` adds start, live inspection, stdin and termination
tools with session-inbox completion notifications. See the
[background shell guide](background-shell.md) for registration and a runnable example.

For configuration-dependent constraints, `@tool(parameter_fields=fields)` accepts
an unbound method `fields(self) -> Mapping[str, FieldInfo]`. It runs once per mount
after `setup` and adds Pydantic `Field` metadata to the named model parameters.
For example, return `{"timeout_seconds": Field(le=self.config.max_timeout_seconds)}`. Annotations
still supply the types and defaults; injected or unknown parameter names are rejected.

Tools run sequentially unless `parallel=True`. Declare shared resource keys for
parallel tools that touch the same file or external object; overlapping keys
serialize those calls. `ReActLoop(max_parallel_tools=...)` limits how many
calls execute at once; a call waiting for an approval answer holds no slot, so
calls that need no approval run meanwhile and every question of the group is
pending together. Results commit in the model's original call order even
when execution finishes out of order. An explicit `override=True` is required to
replace an existing live tool name. Removing that registration restores the
previous owner.

See [the runnable class plugin example](https://github.com/mathisarends/harnessed/blob/main/examples/plugin_authoring/07_class_plugins.py).

## Application metadata and captured tool descriptions

Attach immutable application values without changing the model's tool schema:

```python
from dataclasses import dataclass

from harnessed import Plugin, hook, tool
from harnessed.models import ToolResult
from harnessed.hooks import Next, ReviewToolResult


@dataclass(frozen=True)
class AuditTag:
    category: str


class Workspace(Plugin):
    @tool(readonly=True, metadata=(AuditTag(category="workspace"),))
    async def inspect(self) -> str:
        return "Workspace inspected."

    @hook(ReviewToolResult)
    async def review(self, event: ReviewToolResult, next_: Next[ToolResult]) -> ToolResult:
        tag = event.tool.metadata.get(AuditTag) if event.tool is not None else None
        result = await next_()
        return result.with_note(f"Audit category: {tag.category}") if tag else result
```

`metadata=` accepts a tuple of values with distinct exact Python types. Duplicate
types raise `ValueError`; base-class lookup is not implicit. `ToolMetadata.get(T)`
returns `T | None`. The collection is immutable, and callers must also keep its
values immutable. Metadata stays process-local: it is neither sent to the model
nor automatically persisted. Write an application event if audit storage is needed.

`ToolPolicy`, `ExecuteTool` and `ReviewToolResult` expose `tool: ToolInfo | None`.
The snapshot includes `definition`, `metadata`, `readonly`, `parallel` and `chain`
from the registration captured during planning. It never follows a replacement
registration by name. Calls without a registered tool have `tool=None`; synthetic
structured-answer results do not pass through these hooks. Import `ToolInfo`,
`ToolMetadata` and `ToolChain` from `harnessed` when annotating consumers.

### Select tools without repeating names

Approvals, tool hooks and `session.tools` accept the same `ToolSelector`: an
action enum member or a decorated `@tool` method. Plain strings are rejected, so
renaming a tool with `@tool(name=...)` cannot silently break a rule.

```python
from harnessed import Plugin, hook
from harnessed.hooks import Next, ReviewToolResult
from harnessed.models import ToolResult
from harnessed.plugins import Shell


class ShellNotes(Plugin):
    @hook(ReviewToolResult)
    async def review(self, event: ReviewToolResult, next_: Next[ToolResult]) -> ToolResult:
        result = await next_()
        if event.matches(Shell.run_command) and result.is_error:
            return result.with_note("Read the command output before retrying.")
        return result
```

`event.matches(selector)` on `ToolPolicy`, `ExecuteTool` and `ReviewToolResult`
checks the registration captured for the call; unknown tool names never match.
`ToolInfo.matches(selector)` applies the same rule, including in `CallEnvelope`
selectors. A method accessed on the class matches every registration of that
method; a method bound to a plugin recipe matches only that recipe's mounts.

`session.tools.resolve(selector)` returns the model-visible `ToolInfo`, or `None`
when the selected tool is missing, disabled or lacks services. Use
`tool_name(Shell.run_command)` from `harnessed.tools` for static text such as plugin
instructions. Scripted tests may still call `call("unknown_tool")` to reproduce
what a model sends on the wire.

Direct registry registration accepts the same metadata and chain options.
Schema-defined integrations use `register_external(..., spec=ToolSpec(metadata=...))`
and receive the same captured descriptions, without introducing provider metadata
into the model-facing `ToolDefinition`.

## Tool call envelopes

An envelope is a Pydantic model whose fields the model supplies with a call,
next to the tool's own arguments. Envelope fields describe the call rather than
the tool's input, for example a user-facing label for a UI that narrates what the
agent is doing. Callbacks never receive them:

```python
from typing import Annotated

from pydantic import BaseModel, Field

from harnessed import Plugin, hook, tool
from harnessed.models import ToolResult
from harnessed.hooks import ExecuteTool, Next


class ActionLabel(BaseModel):
    action_label: Annotated[str, Field(description="Short user-facing summary of this action.")]


class Browser(Plugin):
    @tool(envelope=(ActionLabel,))
    async def click(self, element: int) -> str:
        return f"Clicked {element}"

    @hook(ExecuteTool)
    async def narrate(self, event: ExecuteTool, next_: Next[ToolResult]) -> ToolResult:
        if (label := event.envelope.get(ActionLabel)) is not None:
            print(label.action_label)
        return await next_()
```

The model sees one `click` schema with `action_label` and `element`; `click`
receives only `element`. For each call Harnessed:

1. merges the envelope fields into the tool's model-facing JSON schema as its first
   properties, so streamed arguments carry them before the tool's own input;
2. validates each envelope model separately and strictly, then removes its fields
   before `ToolArguments` validation, a `params=` model or an external handler;
3. exposes the validated values as `event.envelope: ToolEnvelope` on `ToolPolicy`,
   `ExecuteTool` and `ReviewToolResult`. `ToolEnvelope.get(T)` returns `T | None`
   by exact type, like `ToolMetadata`.

`envelope=` takes a tuple of distinct `BaseModel` subclasses with at least one
field; `RootModel` is rejected. It is available on `@tool`, `ToolRegistry.tool()`,
`ToolRegistry.register()` and `ToolSpec`, so schema-defined tools registered with
`register_external(..., spec=ToolSpec(envelope=...))` support it too. The captured
`ToolInfo` passed to hooks reports the merged definition and lists the envelope
models in `ToolInfo.envelope`.

### Validation and conflicts

A missing or invalid envelope field fails the call like any other invalid argument.
The model receives a `ValidationError` result, and the tool does not run. Give a
field a default to make it optional.

Envelope field names must not collide with a tool parameter or another envelope's
field, and identically named `$defs` must agree. A conflict raises `ValueError`
when the tool is registered, so a plugin with a conflicting tool fails to mount.
Envelopes require an object parameter schema.

### What stays raw

`ToolCall.arguments` keeps everything the model sent, including envelope fields.
`Tool.CallRequestedEvent`, `Tool.ArgumentsDeltaEvent`, `Tool.CallFinishedEvent`, the
model history and `ToolContext.call` therefore show the label as soon as it streams.
Parsed envelopes are process-local hook data and are not persisted separately.
Tests that execute scripted calls must include required envelope fields, e.g.
`call("click", element=3, action_label="Open pricing")`.

Envelopes are not injected into callbacks. A tool that needs a value should declare
it as an ordinary parameter.

### Envelopes for every tool

`CallEnvelope` adds an envelope to tools it does not own: Python tools of other
plugins, MCP tools and `register_external` tools, registered before or after it.
No tool has to change:

```python
from typing import Annotated

from pydantic import BaseModel, Field

from harnessed import Agent
from harnessed.plugins import CallEnvelope
from harnessed.tools import EnvelopePosition, InvalidEnvelope, ToolInfo


class ActionLabel(BaseModel):
    action_label: Annotated[
        str,
        Field(
            max_length=60,
            description="Short present-tense summary of this call for people watching.",
        ),
    ]


class Rationale(BaseModel):
    rationale: str


def mutating(tool: ToolInfo) -> bool:
    return not tool.readonly


agent = Agent(
    plugins=[
        # Every tool; the label summarizes the arguments, so it follows them.
        CallEnvelope(ActionLabel, position=EnvelopePosition.TRAILING),
        # Mutating tools; the rationale is stated before the arguments.
        CallEnvelope(Rationale, select=mutating, on_invalid=InvalidEnvelope.ERROR),
        Workspace(),  # plugins whose tools stay unchanged
    ]
)
```

`select` receives each tool's declared `ToolInfo` and returns whether the envelope
applies; the default selects every tool. It must be a deterministic, synchronous
predicate, because each tool's merged layout is cached until the set of active
registry-wide envelopes changes. The envelope lasts for the plugin's lifetime;
after unmount, the next request no longer shows its fields. A call planned before
the unmount still strips the fields the model was shown.

`on_invalid` decides what happens when the model omits or malforms the fields:

- `InvalidEnvelope.DROP` (the default for `CallEnvelope`) strips the fields, leaves
  the model out of `event.envelope` and runs the tool. Use it for presentation-only
  fields, so a missing label never fails an action.
- `InvalidEnvelope.ERROR` fails the call like an invalid argument. A tool's own
  `@tool(envelope=...)` always behaves this way.

`position` decides where the fields sit in the tool's schema. Models usually fill
arguments in schema order, though providers do not guarantee it:

- `EnvelopePosition.LEADING` (the default) asks for the fields before the tool's
  input. It suits intent or a rationale the model should state before acting, and
  streams the fields first.
- `EnvelopePosition.TRAILING` asks for them after the tool's input. It suits a
  label or summary that should describe the concrete arguments.

The merged schema lists leading registry-wide envelopes, the tool's own envelopes,
the tool's parameters, then trailing registry-wide envelopes. Each group keeps
registration order, and `required` follows the same order. A tool's own
`@tool(envelope=...)` always leads. `ToolInfo.envelope` and `event.envelope` report
the combined set in schema order. When a tool already declares the same model
itself, its own declaration and its `ERROR` policy win.

Conflicts depend on who owns the tool. A Python tool whose parameter or own
envelope clashes with a registry-wide envelope raises `ValueError`, whichever of
the two mounts second. External and MCP tools are owned by a third party, so a
clashing envelope, or a non-object parameter schema, is skipped for that tool with
a logged warning. The tool keeps working without the envelope.

`CallEnvelope` builds on the registry API, which features can also use directly:

```python
dispose = scope[ToolRegistry].envelope(
    ActionLabel,
    select=mutating,
    on_invalid=InvalidEnvelope.DROP,
    position=EnvelopePosition.TRAILING,
    owner=scope,
)
```

Child sessions started by `Subagents` are isolated and own their plugins, so they
do not inherit a parent's envelopes. Add `CallEnvelope` to the child `Agent` that
should receive it.

### Reading envelopes from events

No extra events are emitted. `ToolCall.arguments` keeps the raw envelope fields, so
the calls on `Tool.CallRequestedEvent` and `Tool.CallFinishedEvent` carry them, and
replay keeps them. A UI can show the label from `Tool.CallRequestedEvent` and look it
up by `call_id` for later execution events. Use `envelope_value` to read one model
from a call without validating dictionaries yourself:

```python
from harnessed.tools import envelope_value
from harnessed.events import Tool

if isinstance(event, Tool.CallRequestedEvent):
    label = envelope_value(event.call, ActionLabel)  # ActionLabel | None
```

`envelope_value` never raises for call content. It returns `None` when the call
carries none of the model's fields or when they do not validate.

## End an action chain

One model response may contain several calls. A context-changing tool can stop
the remaining calls from that response while keeping the turn open:

```python
from harnessed import Plugin, tool
from harnessed.tools import ToolChain
from harnessed.models import ToolResult


class Workspace(Plugin):
    @tool(chain=ToolChain.STOP_AFTER)
    async def switch_context(self, context_id: str) -> str:
        return f"Active context: {context_id}"

    @tool
    async def refresh(self) -> ToolResult:
        return ToolResult("State changed; decide again.", break_chain=True)
```

The default is `ToolChain.CONTINUE`. `STOP_AFTER` runs alone, after earlier
parallel calls finish. Once its execution is attempted, later calls are skipped,
including when execution fails or times out. A denial or disabled tool does not
trigger the boundary because execution never starts. Combining `STOP_AFTER` with
`parallel=True` raises `ValueError`.

`break_chain=True` is a per-result signal. With sequential tools it skips the
remaining calls. With parallel tools it prevents further starts after the signal;
already-started invocations finish normally. Use a sequential tool for a hard
context boundary. A review hook may also request a break. Review, spill and output
limiting cannot clear a break already requested by execution.

Skipped calls receive `ToolStatus.SKIPPED` through the usual `Tool.CallFinishedEvent`
and model history, in the original call order. They have no execution receipt and
do not request approval. Prior effects remain intact. Break signals are durable
in execution receipts and final results; recovery preserves skipped status for
unstarted calls after a recorded break. The next model step can decide again,
subject to the turn's existing limits.

## Hook signatures

`@hook(Event)` and `@scope.hook(Event)` derive the callback type from the event:

| Event kind | Callback |
| --- | --- |
| Emit / log event | `(event: E) -> None` |
| Bail | `(event: E) -> R | None` |
| Waterfall | `(event: E, next_: Next[R]) -> R` |

Async callbacks return those values after awaiting. Additional parameters use
`Inject[T]`. Class-based plugin methods follow the same signatures after `self`.
`Next[R]` is a zero-argument async continuation and may be called once.

Runtime hook events (`PreStep`, `PrepareRequest`, `PrepareOutput`, `StreamModel`,
`ToolPolicy`, `ExecuteTool`, `ReviewToolResult`, `RequestApproval`,
`TurnStopping` and `SessionClosing`) carry `event.session: SessionContext`, not
the application `Session`. The context exposes `id`, `status`, `log`, `messages`,
`last(Event)`, `inbox`, `approvals`, `tools`, `observe()`, `append_message()` and
`emit()`. It cannot start turns, mount plugins or close the session from inside
its own loop. Plugins that need the same view outside a hook declare
`SessionContext` from `harnessed.sessions` as a dependency; resolve other session
services through `Inject[T]`.

Each dispatched event has its own result contract. A generic waterfall lets one
middleware handle actions with independent result types:

```python
from dataclasses import dataclass
from typing import Protocol

from harnessed import Plugin, hook
from harnessed.hooks import Next
from harnessed.kernel import Waterfall


class Intent[R](Protocol):
    async def stage(self, next_: Next[R]) -> R: ...


@dataclass(frozen=True)
class Perform[R](Waterfall[R]):
    intent: Intent[R]


class ActionStage(Plugin):
    @hook(Perform)
    async def stage[R](self, event: Perform[R], next_: Next[R]) -> R:
        return await event.intent.stage(next_)
```

`R` is chosen separately for each event: a find intent can stage `list[str]`,
while a navigation intent stages `bool`. Each concrete intent implements its
own typed stage and can return a result directly or call its continuation.
Delegating through `Intent[R]` keeps the intent, continuation and result related.
Matching a generic event's intent by class does not let Python narrow its result
type and `Next[R]` together.

Tools retain independent parameter lists and native return types; `@tool`
preserves the decorated method's signature. An application wrapper can preserve
those arguments with a `ParamSpec` and bind them once before dispatch:

```python
from collections.abc import Awaitable, Callable

from harnessed.kernel import Scope


async def perform[**P, R](
    scope: Scope,
    intent: Intent[R],
    action: Callable[P, Awaitable[R]],
    /,
    *args: P.args,
    **kwargs: P.kwargs,
) -> R:
    async def terminal() -> R:
        return await action(*args, **kwargs)

    return await scope.dispatch(Perform(intent), default=terminal)
```

This async-action wrapper requires no shared tool argument schema or result
class. Fixed-result events such as `Waterfall[ToolResult]` and explicit result
unions remain useful where the application has that contract. `Any` opts out
of checking the affected types.

The generic middleware body and `scope.dispatch` retain `R`. The current hook
decorator specializes the callable it returns, so direct calls to a decorated
generic method do not retain the same generic inference. Keep typed application
entrypoints in functions such as `perform` and invoke middleware through dispatch.

`scope.dispatch(event, default=terminal)` and
`EventBus.dispatch(scope, event, default=terminal)` also check the result contract.
The zero-argument terminal may return the result directly or an awaitable of it.
The event's result type is invariant: a `Waterfall[str]` rejects an `int` terminal
instead of widening the dispatch result to `str | int`.

Pass several event classes to `@hook(...)` to share one handler:

```python
from harnessed import Plugin, hook
from harnessed.events import Compaction


class CompactionLog(Plugin):
    @hook(Compaction.StartedEvent, Compaction.FinishedEvent)
    def forward(self, event: Compaction.StartedEvent | Compaction.FinishedEvent) -> None:
        print(event.type)
```

The handler must accept every listed event, usually through a union annotation,
and return a value compatible with every event's callback contract. Shared
waterfall handlers also need compatible `Next[R]` continuations. Observer and
waterfall events cannot share a decorator. Sync and async handlers support
`Inject[T]` parameters as usual.

Each event key creates a separate listener, equivalent to stacked `@hook(Event)`
decorators. `priority` and `prepend` apply to every listener, and plugin disposal
removes them all. Repeated keys or overlapping base/subclass keys can call the
handler more than once for a dispatched event.

Ty checks wrong event types, wrong callback results and incompatible continuations
for decorators and direct `scope.on(Event, callback)` registrations. The CI consumer
fixtures include expected failures and reject unused suppressions, so weakening
a signature breaks those checks too. Equal priorities retain registration order;
lower priorities run first. Use `Priority.GUARD` for approval/policy gates and
`Priority.OBSERVE` for measurements around actual execution.

`harnessed.hooks.SessionAborting` lets an opt-in plugin drain background work before
an interruption repairs its log, including when the parent is idle. The hook carries
the owning `SessionLog`. Cleanup must be idempotent: abort and failure paths can both
dispatch it. A plugin should also own cleanup as a Scope effect for rollback.

`harnessed.hooks.SessionClosing` lets an opt-in plugin release live resources when
`session.aclose()` shuts down the driver, before plugin disposal. It receives the
closing session's `SessionContext` and runs once per explicit close. Also register cleanup with
`scope.effect(...)` to cover startup rollback, unmounting and context teardown.

## Multimodal results

A tool may explicitly return `ToolResult((TextPart("Page state"), ImagePart(url)))`.
The content sequence is frozen. Its `text` property projects only text; `with_note`
preserves part order and `with_text` replaces text while retaining images. Exit
codes, denial provenance, spill references and rule-match metadata survive both.

The output limit bounds textual characters while retaining images. ToolOutputPreview stores
large text and retains image parts alongside its preview. Request budgeting and
size rules include an approximate allowance of 1024 tokens per image; a provider
counter can replace the full request estimate. Images are not serialized into
text or silently discarded by those policies. Their actual token use depends on
the selected provider, image resolution and settings.

PydanticAI receives native multimodal tool-return content and handles providers
whose tool channel only accepts text. Image detail is forwarded; `original` maps
to `high` on the native adapter. The current neutral content types cover text and
images, not audio/video/documents.

ToolOutputPreview runs inside ordinary review hooks at `Priority.OBSERVE`, so a default-priority
rule can add a note to the final preview. Rule conditions inspect the original
execution result before lossy spill/limit transforms; their match bits travel with
the canonical result for replay.

## Refer to tools without repeating their wire names

Use decorated method references in policies and scripted model responses:

```python
from harnessed import Approvals
from harnessed.plugins import Filesystem, FilesystemAction
from harnessed.testing import ScriptedModel, call

model = ScriptedModel(
    [
        call(Filesystem.read_file, path="large.log", offset=0, limit=40),
        call(Filesystem.read_file, path="large.log", offset=40, limit=40),
        "Read the requested ranges.",
    ]
)
policy = Approvals(ask=[FilesystemAction.DELETE])
```

`call(method, **arguments)` validates the model arguments immediately, excluding
`self` and injected services. References honor `@tool(name=...)` and reject
arbitrary undecorated functions. For dynamic wire-level tests, string tool names
remain available. Reference arguments are schema-validated at runtime; this helper
does not claim static keyword checking through an arbitrary method's injected
parameters. File offsets and limits count Unicode characters, not bytes or lines.
