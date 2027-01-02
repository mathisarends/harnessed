# SDK reference

Import plugins from `harnessed.plugins`, models and messages from `harnessed.models`
and SDK errors from `harnessed.errors`. `harnessed.experimental` holds features
outside the [compatibility policy](../releases.md#compatibility-policy):
[`Extensions`](../guides/extensions.md) and
[`Autopilot`](../guides/autopilot.md).

## Tracing

`harnessed.tracing` explicitly exports the canonical provider-independent `Tracer`
and `Span` protocols, `current() -> Tracer` and
`span(name, *, scope=None, **attributes)`. The span is a synchronous context
manager that remains active across awaits. Names are used verbatim. An explicit
kernel `Scope` or `PluginScope` overrides the ambient tracer, including selecting
a no-op when no tracer is configured. Selection stays fixed for the open span;
bindings are restored on every exit path and are never persisted.

`traced(fn)` decorates Python functions and coroutine functions without changing
their signature or coroutine kind. Each call uses the module-qualified function
name and source metadata cached at decoration. Arguments and return values are
not automatically recorded. Apply below tool/classmethod/staticmethod
decorators.

Generator functions are rejected; place a `span()` inside their iteration body.
`record(**attributes)` attaches scalar metadata to the innermost Harnessed span
and does nothing outside a span. It restores the parent after nested work,
exceptions and cancellation and isolates concurrent or untraced session
contexts. Explicitly recorded attributes are outside content
filtering/redaction.

`harnessed.plugins.opentelemetry.OTLPTracing(*, export=OTLPExport(), capture_content=False, max_content_length=16384, max_image_bytes=5242880, full_input_messages=False, content_filter=None, trace_hooks=False, max_span_attributes=None)`
fills the `tracer` slot with a session-owned batched OTLP/HTTP exporter. Each
session closes its provider and waits for shutdown. Exporter and resource
settings follow the precedence below.
`OTLPExport(service_name=None, endpoint=None, resource_attributes={})` carries
the `otlp_provider()` settings of the same names. Span content and hook options
match `OpenTelemetryTracer`.

`harnessed.plugins.opentelemetry.otlp_provider(*, service_name=None, endpoint=None, resource_attributes={})`
is an async context manager yielding an SDK `TracerProvider` with batched
OTLP/HTTP export. It requires `harnessed[otel]`. Open once around all agents and
sessions using the provider; exiting shuts down only that provider outside the
event loop, including on errors and cancellation. It never installs a global
provider.

When supplied, `service_name` must contain non-whitespace characters and
overrides `service.name` in resources and environment variables.
`resource_attributes` accepts a mapping of OTel attribute values; explicit
values override resource environment attributes without mutating the mapping.
`endpoint` is a full trace ingestion URL; None uses exporter environment
configuration. Headers, timeouts and sampling remain configured through standard
OTel settings. Shutdown attempts to drain batches and does not confirm
destination ingestion.

`harnessed.plugins.pricing.Pricing()` requires `harnessed[pricing]`. It is a
`PriceUsage` plugin that sets the cost of usage without one from the current
genai-prices data and keeps reported costs. Unknown models keep `cost=None`.
`harnessed.plugins.pricing.live_prices()` is a context manager that refreshes
that data hourly in a shared background thread until it exits. Neither starts a
thread or makes a network call outside `live_prices()`.

`harnessed.plugins.opentelemetry.OpenTelemetryTracer(*, tracer_provider=None, capture_content=False, max_content_length=16384, max_image_bytes=5242880, full_input_messages=False, content_filter=None, trace_hooks=False)`
replaces the `tracer` slot and requires `harnessed[otel]`. It emits nested
runtime spans through the application's OpenTelemetry provider, without owning
its exporters or shutdown. Import the integration explicitly; public SDK facades
remain usable without the extra. Pass an existing application provider directly
when one is already configured; the helper is optional. Content capture and
limits stay on the plugin.

`capture_content` accepts a boolean or `ContentCapture`. Use
`ContentCapture.redacted(*secrets, include_exception_messages=False)` to capture
portable conversation and tool content while masking registered literal text
values, including their occurrences in subsequent model history. Each secret is
a string or a `SecretText` wrapper with `get_secret_value() -> str`, such as
Pydantic `SecretStr`. No settings framework is required. Values are snapshotted
at policy creation, omitted from its repr and rejected when empty or invalid.

Recreate the policy on credential rotation. Matching is case-sensitive and
covers substrings and object keys, including overlaps; encoded copies and
unknown secrets require application rules. Exception text requires the policy's
explicit opt-in. The boolean `True` retains plain content capture, including
exception text. Wrapped text secrets and Pydantic `SecretBytes` encountered
during portable conversion are masked in either mode.

`content_filter` is a synchronous `TraceContentFilter`, taking `TraceContent`
and returning `TraceContent | None`. These types and `TraceContentKind` are
exported by the optional integration. The callback receives a detached portable
JSON value before serialization or truncation, with its kind and optional tool
name. It covers turn input/output, model input/output, tool definitions,
resolved settings, output schemas, tool arguments/results and exception
messages.

Return None to omit a field, or replace its value while preserving its identity;
exception messages must remain strings. Registered literals are masked after the
callback, including in replacement values, and before serialization and limits.
Filter and redaction failures omit the field, set a content-free marker and
preserve the agent's original outcome.

Capture must be enabled; metadata remains outside content filtering and
redaction. `ContentCapture` and `SecretText` are exported by the optional
integration alongside the filter types. Model spans export OpenInference
`llm.input_messages`, `llm.output_messages`, `llm.tools` and
`llm.invocation_parameters` attributes instead of JSON blobs.
`max_content_length` limits each text part and tool-argument string, with an
explicit truncation marker.

Each distinct image is exported whole on the first model span of the session
that includes it, up to `max_image_bytes`; later or oversized occurrences become
text placeholders. By default a model span lists only messages that earlier
model spans of the session did not show and records the omitted count in
`harnessed.input_messages.inherited`; `full_input_messages=True` lists every
request message.

Filters see images as digest stand-ins and can drop them but never read their
data. On turn and tool spans, each content field has its own serialized
character budget. Truncated content remains valid JSON and reports original
length and omitted-item counts after filtering/redaction. Turn summaries contain
accepted user input and the last assistant message, including validated
structured output and partial-result metadata.

`trace_hooks=True` opts into `harnessed.hook` spans for invoked listeners, with
identity metadata and inclusive Waterfall timing. Hook dispatch binds the
selected tracer even when this option is false; library work in hooks can use
the public facade. The optional standard-library-only kernel
`HookInstrumentation.invoke(scope, invocation)` boundary preserves dispatch
semantics and resolves from the dispatching scope. Automatic hook source-location
caching and duration filtering remain future work.
See [tracing](../guides/tracing.md) for Phoenix and Langfuse configuration,
content capture, parent context and the emitted attributes.

## MCP client

Install `harnessed[mcp]` and import `MCP` from `harnessed.plugins.mcp`. The
extra installs FastMCP's client and the tasks extension. Harnessed consumes
external MCP servers; server hosting and exporting Harnessed tools over MCP are
outside this SDK. `MCP.http(name, *, url, headers=None, auth=None, ...)`
connects over Streamable HTTP through FastMCP. `auth` accepts a bearer-token
string, `"oauth"` or an `httpx.Auth` instance.

`MCP.stdio(name, *, command, args=(), env=None, cwd=None, ...)` connects to an
installed stdio MCP server, managing its subprocess for the client. Both accept
`tools=MCPTools(include=None, readonly=(), actions={}, parallel=False, eager=False, tool_search_description=None)`
and
`timeouts=MCPTimeouts(startup_seconds=10.0, call_seconds=60.0, task_seconds=600.0)`.
With [`ToolSearch()`](../guides/tool-search.md), selected MCP tools are deferred
by default. Set `eager=True` to keep the server direct or name single tools with
`eager=("search",)`. The optional search
description summarizes the server in the search directory.

`MCP(name, *, transport: MCPTransport, ...)` accepts a custom transport recipe
implementing `create() -> fastmcp.client.transports.ClientTransport`. Each mount
owns one connection and a fixed catalog of namespaced tools. Use `skills=True`
and `server_instructions=True` to include discovered skills and server guidance
in the session prompt. `task_seconds` bounds accepted background tasks.
`input_handlers=MCPInputHandlers(...)` opts into callbacks for elicitation,
sampling or roots. Import `MCPInputHandlers`, `MCPTools` and `MCPTimeouts` from
`harnessed.plugins.mcp`. See the [MCP guide](../guides/mcp.md).

## Session tool inspection and plugin services

Plugin lifecycle methods use `PluginScope` from `harnessed`:
`async def setup(self, scope: PluginScope) -> None` and
`async def teardown(self, scope: PluginScope) -> None`. The same concrete view
shares the activation's service/event environment and cleanup stack. It exposes
resource acquisition, owned registrations, service publication, typed hooks and
explicit lookup, without composition or closure operations.

An active plugin reads the same view as `self.scope`. Advanced session
integrations and standalone kernel plugins retain the full `Scope` and
`session.scope`. See the [activation
contract](../guides/plugins.md#activation-scope-and-lifecycle-contract).
Model-visible input uses messages and `PrepareRequest` hooks; per-call services
use `ToolContext`.

`session.tools` is a live, read-only mapping. Use `session.tools.names` for a
`frozenset[str]`, `session.tools["read_file"]` for a visible `ToolDefinition`,
and `session.tools.values()` to iterate definitions. Iterating the mapping
itself yields names. Missing, disabled or inactive tools raise `KeyError` on
lookup. Existing views reflect activation, removal and replacement, using the
same visibility rules as model requests. Register tools through plugins.
`session.tools.resolve(selector)` returns the visible `ToolInfo` for an action
enum member or decorated `@tool` method, or `None`. `ToolSelector`,
`ToolReference` and `tool_name(method)` are exported by `harnessed.tools`.

Plugin authors import `SessionContext` from `harnessed.sessions`,
`SystemPromptStore` from `harnessed.prompts` and `ToolRegistry` from
`harnessed.tools`. `SessionContext` is the in-loop
session view carried by runtime hook events as `event.session`; it reads state,
appends messages, records observations, emits events and requests approvals, but cannot run, mount or close.
Applications obtain the same view from `session.plugin_context`. The application
`Session` stays outside injection. Use `harnessed.tools.SessionTools` when
annotating the read-only tool view.

`session.inspection` is the same `SessionInspection` service a plugin receives
with `needs(SessionInspection)`. Import it, `InspectionSnapshot` and
`ToolDiagnostic` from `harnessed.sessions`. Its two operations read current state.

* `snapshot()` returns the retained mounts and visible services from
  `Scope.inspect_plugins()`, plus `tools.declared` (mount ID to tool names) and
  `tools.registered` (tool name to current owner ID, including disabled tools).
  Direct scope registrations have no mount ID.
* `explain_tool(name)` returns availability, the current owner's `mount_id`,
  missing call services and any disabled reason. When no registration exists,
  `candidates` lists matching declarations, including waiting and failed mounts.
  An empty tuple in this case means the cause is unknown.

The optional `Introspection` plugin from `harnessed.plugins` exposes a bounded
subset to the model. See [live inspection](../guides/plugins.md#inspect-a-live-session).

Third-party decorators attach a `Registration` using
`harnessed.kernel.registration(recipe)(callback)`. This preserves the callback's
identity, signature and other declarations. Dependencies and activation-bound
methods follow the native registration lifecycle; recipes own cleanup through
the supplied scope. See [method declarations](../guides/plugins.md#third-party-method-declarations).

## Approval policy

Pass `approvals=Approvals.auto(model=review_model)` to `Agent` to review
unmatched calls automatically. This combines `default=Decision.ASK` with
`AutoReview`. The shortcut accepts `rules`, `guard`, `max_risk`, `approver`
and `timeout_seconds`. Its fallback stays `ASK` even when the rules contain
an allowlist.

`rules=ApprovalRules(allow=..., ask=..., human=..., deny=...)` lists the
explicit rules. With the full `Approvals(...)` constructor, omitting `allow`
permits unmatched tools by default. Supplying an allowlist makes the default
denial, including for read-only tools. `ask`, `human` and `deny` can restrict
individual actions. `default` sets an explicit fallback. Rules take `StrEnum`
action keys and decorated methods.

MCP clients bind remote names to the same action keys using
`MCPTools(actions=...)`. An optional `guard(plan)` can tighten any matching rule
or fallback. `Decision.HUMAN` and `human=True` on individual questions require a
fresh answer through the trusted approver or live UI. Remembered approvals match
exact arguments and execution context unless `grant_key(call)` explicitly groups
arguments. Target matching still applies.

Callbacks answer with `request.allow(remember=True)`, `request.allow()` or
`request.deny()`. The corresponding session operations accept a request ID. Use
`reviewer=AutoReview(model=...)` to assess the risk and user authorization of
each pending call. Set `max_risk=` to require a human above a risk ceiling.
`ApprovalResolvedEvent.review` keeps the recommendation across handoffs. Pass a
sync or async `policy(request, assessment) -> Decision` for a Python decision
rule.

Import `ApprovalReviewRequest` and `ReviewAssessment` from
`harnessed.approvals`, and `RiskLevel` and `UserAuthorization` from
`harnessed.models`. Alternatively, pass `instructions=` to have the model apply
a written policy. Custom reviewers implement `ApprovalReviewer` from
`harnessed.approvals`. A deferred review uses the existing approval responders.
Policies can inspect original admitted text in `request.user_instructions` and
backend-supplied target metadata in `request.execution`. See [approval
configuration and response timeouts](../guides/approvals.md).

## Tool presentation

`@tool(presentation=ToolPresentation(...))` attaches
immutable display and JSON integration metadata to native tools. Import
`ToolAnnotations`, `ToolIcon` and `ToolPresentation` from `harnessed.tools`. Policy,
execution and review hooks expose the captured `ToolInfo.presentation`; display
values do not change model argument schemas or grant approval. See
[tool display and integration metadata](../guides/tools.md#tool-display-and-integration-metadata).

## Subagents

`AgentTool(agent, *, name, description="", output=None, action=None)` from
`harnessed.plugins` exposes `name(task: str)` returning text or validated JSON.
Use a `StrEnum` action for approvals. [Agent tools](../guides/subagents.md#offer-an-agent-as-a-tool)
share the limits below, using defaults unless `Subagents` is mounted.

`Subagents(agents, *, max_parallel=3, max_calls=16, max_depth=1, timeout_seconds=180.0, max_steps=8, token_budget=None)`
from `harnessed.plugins` adds
`spawn(agent, task, *, fork=False, token_budget=None)`,
`followup(child_id, task, *, token_budget=None)`,
`status(child_id, timeout_seconds=10.0)`, `send(child_id, message)`,
`wait(child_id, timeout_seconds=30.0, *, run_id=None)`, `cancel(child_id)` and
`delegate(agent, task, *, fork=False, token_budget=None)`. Values in `agents`
implement `ChildSessionFactory`, including `Agent`. `spawn` returns after admission.
`delegate` waits for a receipt. Snapshots report the smaller of the requested
and configured budgets, both optional. Child `Limits` and ancestor budgets apply.

`status` asks the child for an explicit report, coalesces pending requests and
forwards late answers through the parent inbox. The default depth is one;
children cannot raise an inherited limit. See
[subagents](../guides/subagents.md) for approvals, limits, recovery and
ownership.

## Workspace providers and tools

From `harnessed.plugins`, use `[LocalWorkspace(root=path), FileTools(), ShellTools()]`
or `[CustomWorkspace(filesystem=storage), FileTools()]`. Providers supply services.
Tool plugins expose operations to the model. Missing services fail startup by default.

- `harnessed.backends` exports `Filesystem`, `LocalFilesystem`, `FileStat`,
  `SearchResult` and `search_files`. With `files = needs(Filesystem)`, use
  `await files.read("notes.txt")`. Paths accept `str | PurePath`.
- `harnessed.backends` exports `Shell`, `LocalShell` and `ProcessResult`.
  With `shell = needs(Shell)`, `await shell.run(["git", "status"])` defaults
  to `cwd=Path(".")` (workspace root) and `timeout_seconds=30`.

## Sandbox plugins

Import `Sandbox`, `DockerSandbox` and `BubblewrapSandbox` from `harnessed.plugins`.
Compose one with `ShellTools()` and `FileTools()`. Docker requires `image`
and Bubblewrap a dedicated `rootfs`. Import `Workspace`, `NetworkAccess`,
`SandboxLimits` and `WorkspaceSnapshot` from `harnessed.sandbox`.

Omit `workspace` for a fresh writable copy of the
[plugin contributions](../guides/workspace-files.md), empty by default.
Options include `workspace=Workspace.copy_from(path)` or
`Workspace.mount(path, readonly=True)`, `network=NetworkAccess.NONE`, explicit
`env`, `SandboxLimits`, `max_output_bytes` and `startup_timeout_seconds`. Install
the native runtimes separately. Pass `commands=` with `DockerCommands`
from `harnessed.sandbox.docker` to configure `docker`, OCI `runtime` and
image `python`, or `BubblewrapCommands` from `harnessed.sandbox.bubblewrap`
to configure `bwrap`, `systemd-run`, `systemctl` and rootfs `python`.

`box = session.plugin(sandbox)` exposes `box.shell` and `box.filesystem`.
`box.filesystem.grep(query, pattern="**/*", limit=100)` returns
`SearchResult(matches, scanned_files, notes)` in one worker request.
`await box.export(source=..., destination=...)` copies one bounded binary file to the host.

See [Docker lifetimes and snapshots](../guides/sandbox-lifetimes.md) for
`temporary()`, `create()`, `connect(ref)`, `remove(ref)`, `box.snapshot()` and
`docker.restore(snapshot)`.

`ShellTools(network_on_request=True)` adds `network` and `reason` to `run_command`.
It requires `SupportsNetworkCommands`. See [network requests](../guides/network-requests.md).

Text ranges count Unicode characters; a range beyond the transfer budget raises
`ValueError`. Invalid UTF-8 raises `UnicodeError`. `ShellTools`
configures only its tools; set `env` and `max_output_bytes` on the sandbox or
backend. Shell deadlines include queueing and launcher startup, and expired
sandbox startup raises `TimeoutError`.

`Sandbox(backend=MySandboxRuntime, workspace=...)` takes a zero-argument
`SandboxRuntime` factory. The plugin's `config.workspace` is `None` for plugin
inputs. The runtime receives a `SandboxConfig` with a concrete `Workspace`
and must finish copying any staged files during `start(config)`. After startup,
`shell` and `filesystem` are ready. `aclose()` owns cleanup. See [sandbox lifecycle and runtime
requirements](../guides/sandboxes.md).

## Voice agents

[`harnessed.openai_live`](../guides/voice.md) requires `harnessed[openai-live]`.
`VoiceAgent(agent, *, model=VoiceModel.GPT_LIVE_1_2,
voice=Voice.MARIN, instructions=VoiceInstructions(), answer_instructions=...,
announcements=Announcements(), provider_options=None, client=None)` accepts
`VoiceOptions` or a mapping.

| Async context manager | Stream | Media |
| --- | --- | --- |
| `voice.stream(offer)` | `VoiceStream` | WebRTC `sdp_answer` |
| `voice.websocket(on_audio=..., audio_format=None)` | `SocketVoiceStream` | `started`, `live.input_audio.append(bytes)` |
| `voice.attach(session_id)` | `VoiceConversation[LiveControl]` | Detach on exit |

All accept `session=None`, `buffer_size=256`, `on_event=None` and `on_raw=None`.
Iterate for agent events, `SpeechDeltaEvent`, `SpeechEvent`, `DelegationEvent`
and `VoiceDeliveryFailedEvent` for rejected automatic messages (`ReplyChannel.SPOKEN` or `.SILENT`).
`Transcript` assembles `SpeechFragment` values.

`stream.live` provides `LiveControl` or `SocketControl`. `LiveReceipt.wait(timeout_seconds=...)`
returns confirmation or raises `LiveCommandError` on rejection. `LiveEvent`
includes `DelegationVideoDeltaEvent` and `UnknownLiveEvent`.

`await stream.result()` returns
`VoiceResult(reason, duration_seconds, transcript, *, usage=None, closed=None)` or raises
the terminal failure.

## Background shell commands

`ShellTools(cwd=".", *, timeout_seconds=30.0, max_timeout_seconds=600.0, background=None, network_on_request=False)`

`ShellTools(background=BackgroundCommands())` requires a shell implementing
`SupportsBackgroundCommands`, such as `LocalShell`. Otherwise session startup
raises `ConfigError`.

Import `BackgroundCommands` from `harnessed.plugins`. It accepts `wait_seconds=10`,
`timeout_seconds=None` (inherit the shell timeout) and `max_commands=32`.
`run_command(argv, wait_seconds=0)` returns a mount-scoped ID immediately.
With a positive wait the command returns its output if it finishes in time.
Use `read_command`, `write_command`, `terminate_command` and `list_commands`
to manage ongoing work.

Completion, failure, timeout
or cancellation queues one durable session-inbox notification and wakes an idle
agent. Output stays behind the normal `read_command` tool pipeline. Process trees
are cleaned up on termination, plugin disposal, backend replacement and session
closure; live handles are not restored or replayed. Backend capture limits and
the 600-second maximum deadline still apply.

`SupportsBackgroundCommands`, `RunningProcess`, `ProcessSnapshot` and `ProcessState` are
exported from `harnessed.backends`; the tool results `CommandInfo` and
`CommandResult` from `harnessed.plugins.shell`. See
[registration, tool sequences and lifecycle](../guides/background-shell.md).

## Agent

`Agent(*, model=None, instructions=None, approvals=None, context=None, limits=None, plugins=(), loop=None,
plugin_validation=PluginValidation.ERROR)` is the reusable definition that opens
every session. It lists the model when supplied, then token estimates, context,
system prompt, approvals, loop, skill tools, optional limits and the supplied `plugins`.
See [slots and defaults](#slots-and-defaults).

| Member | Behavior |
| --- | --- |
| model | Harnessed Model or provider:model string; wrap native models with PydanticAIModel |
| instructions | Application instructions as text or a SystemPrompt, followed by the selected plugins' instructions. |
| approvals | Application approval rules, defaulting to allow |
| context | A `ContextStrategy`. The default `Context()` keeps conversation history with optional compaction. `CurrentState()` selects inputs and observations for the active step. A summarization model name is resolved when the agent is built |
| limits | Optional [`Limits`](#turn-limits) policy for steps, shared tokens and elapsed time |
| plugins | Iterable of Plugin instances and nested lists or tuples, flattened in order |
| loop | A `Loop`; defaults to `ReActLoop()` with unbounded steps, tool execution and output retries |
| plugin_validation | ERROR rejects unresolved plugins at session startup; WARN emits PluginDependencyWarning and retains them for later activation |
| agent.plugins | Flat tuple of every plugin a session mounts: the ones placed for the other arguments, then `plugins` |
| agent.model, agent.instructions, agent.approvals, agent.context, agent.limits, agent.loop | The values the agent was built from |
| agent.describe() | Immutable CompositionDescription with every plugin in mount order, and under `fixed` the services mounted before the list |
| agent.prompt | Inspectable PromptComposition with final order, origins and format |
| agent.session(*, state=None, id=None, store=None, commit_timeout_seconds=None, restore_outputs=()) | Open a Session; with id and store it reopens what the store holds for that ID or starts fresh, and writes every commit through store.write inside log admission, which must not write to or flush its own session; commit_timeout_seconds bounds each write and fails it with CommitTimeout, shared by subagent sessions; state continues an in-memory SessionState |
| agent.run(content, state=None, **options) | Run one turn from text or a Message and return its terminal result and state |
| agent.child_session(request) | Factory boundary for a fresh parent-owned child; application code normally uses Subagents |
| SessionState.from_json(payload) / state.to_json() | Validate or encode the canonical conversation snapshot in memory |
| SessionState.from_dict(document) / state.to_dict() | The same snapshot as a JSON-compatible dict, for example a JSONB column |
| SessionState.from_messages(messages, *, assets=()) | Start a conversation from Harnessed messages, oldest first, with the bytes of their referenced images; rejects system messages and unanswered tool calls with SessionFormatError |

`SessionStore`, `StoredSession`, `StoredDocument`, `SessionCommit`,
`StoredMessage` and `SessionCheckpoint` are exported from `harnessed.sessions`.
Harnessed stores nothing itself. An application implements `SessionStore` with
two methods. `read(session_id)` returns `StoredSession(messages, checkpoint)`
with every stored document of that session, each a dict, JSON string or JSON
bytes, or `None` for an unknown ID. `write(commit)` stores one `SessionCommit`
in one transaction.

`SessionCommit(session_id, messages, checkpoint, events=())` carries the
`StoredMessage` values recorded since the previous commit, keyed by `position`,
the current `SessionCheckpoint` and the recorded events since the previous
commit. Insert the messages, replace the checkpoint and map domain rows from
`events` in one application-owned transaction. Harnessed never reads the events
back. Old messages are not written again on reopening.

Token deltas are excluded. Commits are awaited inline at input, model/tool
intent, result, pause, turn-end and custom recorded event barriers. Other
recorded events travel with the next barrier, `session.flush()` or close. Child
sessions write through their parent's store. A store exception reaches
run/result/stream consumers and rejects later admissions; reopen the session by
its ID.

Opening rejects invalid messages and documents of another session with
`SessionFormatError`. It ignores unknown fields and drops an unreadable part of
the checkpoint with a logged warning. With a store, `state=` is accepted only
for an ID the store does not hold. Messages, checkpoints and states are frozen
Pydantic dataclasses with `to_dict()` / `from_dict()` and `to_json()` /
`from_json()` canonical encodings that need no plugin catalog. The application
owns pool lifetime and coordinates active workers per ID.

Closing a paused session with a store writes its open turn; reopening it remains
paused. See [sessions](../guides/sessions.md) for resuming, output-validator
restoration and [stored documents](../guides/sessions.md#stored-documents).

Import `PluginValidation` from `harnessed`. Session startup checks all waiting
plugins after publishing session services and settling their setup, before
starting the runtime or resuming queued work. By default it raises
`PluginDependencyError`, a `ConfigError` from `harnessed.errors`. Its `.issues`
tuple contains immutable `PluginDependencyIssue` snapshots with `.plugin`
(`PluginSpec`) and `.missing` (service keys, preserving their identity).
`PluginValidation.WARN` emits one `PluginDependencyWarning` with the same `.issues`
and permits later activation. Setup failures still propagate in either mode.
See [startup validation](../guides/plugins.md#session-startup-validation).

### Share services between sessions

The application owns what several sessions share, such as a connection pool. Open
it, then list it as a `Service` in each agent that needs it:

```python
from dataclasses import dataclass

from harnessed import Agent, Plugin, Service, needs, tool


@dataclass(frozen=True)
class Products:
    names: tuple[str, ...]


class Catalog(Plugin):
    products = needs(Products)

    @tool(readonly=True, description="List the products in the shared catalog.")
    def list_products(self) -> list[str]:
        return list(self.products.names)


products = Products(("tea", "coffee"))
shop = Agent(model="openai:gpt-5", plugins=[Service(Products, products), Catalog()])
answer = await shop.run("Which products do you carry?")
async with shop.session() as conversation:
    await conversation.run("Tell me about tea.")
```

Sessions receive the same instance. Each one has its own tools, plugin
activations, event listeners, diagnostics and history. `Service` publishes the
value and does not close it. Keep the resource open until its sessions have
closed, for example by entering it in an outer `async with`. A
[specialist](../guides/subagents.md) uses the services its own agent lists.

### Slots and defaults

Each argument of `Agent` places one plugin. A slot holds one plugin, so a second
one in `plugins` raises `PluginConflict`.

| Slot | Argument | Default |
| --- | --- | --- |
| model | `model`, or a `Service(Model, model)` in `plugins` | None; a session needs a model to open |
| prompt | `instructions` | Renders the plugins' instructions and skills alone |
| approvals | `approvals` | `Approvals()` allows every tool |
| context | `context` | `Context()` budgets the input; pass `compaction` to summarize automatically |
| loop | `loop` | `ReActLoop()` |
| limits | `limits` | Unbounded |
| skill_tools | None; always `SkillTools()` | Loads the skills plugins bring |

`TokenEstimates()` provides the session's `TokenCounter`: local estimates that
each reported input token count calibrates. It claims no slot.
`Service(TokenCounter, value)` in `plugins` replaces it. Declare
`needs(TokenCounter)` on a plugin that counts tokens.

`Agent` resolves model names in `model` and in the summarization model of
`context`. A `Context` mounted on an open session needs a `Model` instance.

The session log, tool registry and system prompt store are not plugins in the
list. They are the vocabulary plugins build on, and `describe().fixed` names the
services mounted before the list.

### Loop

A `Loop` is the plugin in the `loop` slot. Import `Loop`, `ActiveTurn` and
`StepSettings` from `harnessed`. The session reads the loop at the start of each
turn and calls `run_turn(turn)`. `ReActLoop` is written against this contract.
See [writing a loop](../guides/plugins.md#write-your-own-loop).
For offline tests, inherit [`harnessed.testing.contracts.LoopContract`](../guides/testing.md#test-a-custom-loop)
and implement `create_loop() -> Loop` to supply a fresh recipe per test.

| Member | Behavior |
| --- | --- |
| `Loop.run_turn(turn)` | Start the turn, run its steps and record its end. Returning with the turn open raises `RuntimeError` and fails the run |
| `Loop.step_settings` | The `StepSettings` of this loop's steps, read once per turn; defaults to those of `ReActLoop()` |
| `turn.id` | The turn's identifier |
| `await turn.start()` | Start the turn and return its [`TurnStart`](#state-records). A new turn records `TurnStartedEvent` with the resolved limits. A turn continued after an interruption records nothing and returns its recorded start. Repeated calls return the same value |
| `await turn.step()` | Run one step and return its record, or `None` when the turn ends through input rejection, a step policy, or its reserved summary |
| `turn.steps` | The answered steps so far, including those from before an interruption. A model call interrupted before its answer is not listed |
| `turn.spent_tokens` | Input and output tokens billed so far in the turn |
| `await turn.may_stop()` | `False` while steered input waits, an interrupted model call has no answer or a `TurnStopping` hook continues the turn |
| `await turn.end(outcome=TurnOutcome.COMPLETED)` | Record the end of the turn. `REJECTED` also removes this turn's input if it is still queued, in the same commit |
| `turn.ended` | Whether the end is recorded |

`StepSettings(tool_timeout_seconds=..., max_parallel_tools=..., on_max_tokens=...,
output_retries=..., error_formatter=...)` is keyword-only and immutable.

### Context strategy

`CurrentState(*, past_steps=0, max_tokens=None, max_tool_output_chars=32_000,
reserve_tokens=0)` selects the system prompt, the active turn's inputs and
the current step's observations. A nonnegative integer `past_steps` includes
up to that many completed steps from the same turn, with all their
tool results and without earlier observations. An output correction also
includes the rejected answer with its tool results. Selection preserves message
order, request hooks' edits and the session history. This strategy performs
no compaction. See [current state](../guides/context.md#show-only-the-current-state).

A `ContextStrategy` is the plugin in the `context` slot. Import it from
`harnessed`. The session asks the strategy in its scope at the three points
below. Each operation defaults to doing nothing, and `Context` implements them
with history compaction. See
[replacing the context strategy](../guides/compaction.md#replace-the-context-strategy).

| Member | Behavior |
| --- | --- |
| `await strategy.prepare(request, model=...)` | Return the `ModelRequest` to send for a step |
| `await strategy.recover(request, model=...)` | Called after a context overflow when another step remains and no reply has been recorded for the attempt. `True` makes the next step eligible for a retry, and `False` propagates `ContextLengthExceeded`. `ReActLoop` allows one context retry per turn |
| `await strategy.compact(request, model=...)` | Called for `session.compact()`; returns the recorded `CompactionAppliedEvent` or `None` |
| `keeps_history` | Class attribute. `True` declares that requests contain every message compaction has not removed |

## Composition

Compose an agent with a model, instructions, loop, context, approvals and an
ordered iterable of plugins. Nested lists and tuples expand in place at any
depth. Every leaf must be a `Plugin` instance. Two plugins claiming the same
slot raise `PluginConflict`.

Return plain lists from composition functions and include conditional features
when building the list. `agent.describe()` exposes the configured model and loop
and a tuple of plugin descriptions with their names, slots and declared
dependencies. The tuple includes the plugins placed for the other arguments. The
runtime mounts this configuration for each session. See [plugin
composition](../guides/plugins.md).

Start with `Agent(model="openai-responses:gpt-6.1-terra")` to select a model.
Provider strings automatically select the PydanticAI adapter. Use `PydanticAIModel` from `harnessed.models.pydantic_ai` for generation defaults
or adapter options; wrap a native
PydanticAI model when configuring its provider or client. See
[model configuration](../guides/models.md#choose-a-model).

Model generation defaults live on `model.settings: GenerationSettings`, exported
from `harnessed.models`. Configure `PydanticAIModel(..., settings=GenerationSettings(...))`
and optionally override concrete values with `session.run(..., settings=...)`.
`max_tokens` and `temperature` are typed fields; JSON provider options use
`provider_options`. None inherits a default. The effective request snapshot stores
these settings once, and `ModelRequestedEvent.model` records the selected
`ModelInfo`. See [model settings and ownership](../guides/models.md#settings-and-ownership).

## System prompt composition

`Plugin.instructions()` returns a string for an untitled section, an
`Instructions` value with optional metadata, or a tuple of either for multiple
sections. The base method returns an empty tuple. Overrides synchronously derive
content from recipe configuration, without services or activation state.

`SystemPrompt(*parts, format=PromptFormat.PLAIN)` is an immutable content document.
Parts are strings, `Instructions`, nested documents or `None`; `None` is normalized
away. The outermost format controls all nested content. PLAIN joins text with blank
lines, MARKDOWN adds optional level-two headings, and XML escapes section content.

`SystemPrompt.from_sections(sections, *, format=PromptFormat.MARKDOWN)` takes
a `Mapping[str, str]` of titles to text. It snapshots the entries in iteration
order as `Instructions` values. Titles must be non-empty, single-line strings.
Use the [positional constructor](../guides/context.md#compose-content-and-select-a-renderer)
for repeated titles or mixed content.

The agent appends each selected plugin's block in plugin-list order, whether
`instructions=` is omitted, text or a `SystemPrompt`. Providers run once at agent
construction. A plugin can expose configuration that controls the content of its
block.

`Instructions(text="", title=None, description="")` is a content value, not a
plugin descriptor. `from_file(path=..., title=..., missing_ok=False)` and
`from_factory(factory=..., title=..., description=...)` defer reads or async
callbacks taking `PluginScope` until each session opens. Factory registrations
and cleanup have session ownership; ordinary plugin lifecycle registrations have
activation ownership. Passing an existing kernel `Scope` to `render()` supplies
its stable `scope.plugin_scope` view to the factory.
`print(agent.prompt)` shows final order and origins;
`await session.prompt.render()` returns the instructions in force.

`async with session.mount(plugin)` evaluates the plugin's instruction method and
content sources once per activation. Text mounted before the first step joins the
system prompt in the session's prompt format. Later text, its replacement and its
withdrawal are appended as system messages. Failures roll back the mount.
See the [context guide](../guides/context.md#instructions-of-runtime-mounts).

Use `await session.mount(plugin)` for a manually managed handle, and close it with
`await handle.aclose()`.

## Session

`session.children` exposes immutable child snapshots. Use `child.runs` for
all runs and `child.latest` for the latest one. `session.parent` is the
child's [`ParentLink`](#state-records) or `None`. `session.usage` counts local usage.
`session.tree_usage` adds recorded child receipts recursively. These inspection
properties are also available on `SessionLog`. Running or interrupted children
may have incomplete recorded usage.

### State records

`session.parent`, `turn.start` and the approval queries return records from
`harnessed.sessions`. A live and a reopened session return equal records, and
reading them records nothing. Hooks, streams and `commit.events` still carry
the events that changed this state.

| Record | Returned by | Fields |
| --- | --- | --- |
| `ParentLink` | `session.parent` of a child session | `session_id`, `turn_id` and `call_id` of the delegation, `agent`, `depth`, `depth_limit` |
| `TurnStart` | `turn.start` of `session.turns`, `await turn.start()` in a loop | `turn_id`, `input_id`, `settings`, `output_type` (the output type's key or `None`), `limits`, `final_step`, `prior_tokens` |
| `PendingApproval` | `session.approvals.pending` | `request_id`, `call`, `reason`, `scope`, `grant_id`, `identity`, `execution`, `human`, `review` |
| `ApprovalGrant` | `session.approvals.grants`, `session.approvals.grant_for()` | `request_id`, `tool`, `scope`, `identity`, `call_id`, `reason`, `source`, `review` |

A grant keeps the tool name and the matching identity, not the arguments of the
call it answered.

`session.inbox.steer(content, during_run=handle.id)` admits guidance only while
that submitted run is queued or open. The check is atomic with inbox admission;
after completion it raises `SessionStateError` instead of starting a new turn.

| Member | Behavior |
| --- | --- |
| run(content, output=None, attachments=(), settings=None, max_steps=None, token_budget=None) | Queue and await this turn's RunResult[T]; content is text or a UserMessage, as on Agent.run() |
| token_budget | Current or latest turn's `TokenBudget` from `harnessed.sessions` with limit, spent, reserved and remaining tokens, or `None` when unbounded |
| submit(content, output=None, ...) | Acknowledge queued input and return RunHandle[T] |
| stream(content, output=None, ...) | Async context manager yielding RunStream[T]; iterate it for UI and custom events, ending with RunResultEvent |
| steer(content, attachments=()) | Send a next-step correction and return its InboxItem |
| observe(message: UserMessage, source=..., refs=()) | Buffer the latest text/image snapshot per source for the next step; recorded snapshots stay unchanged until compaction or an explicit retention policy |
| append_message(message: UserMessage) | Append a user message for subsequent model requests without starting a turn or invoking the model; commit before returning when a store is configured |
| inbox.pending / remove(id) | Frozen in-memory queued input / admitted removal |
| pause() / resume() | Pause at a committed step boundary / continue |
| stop(keep_inbox=False) | Finish this step, end its turn, return to idle |
| abort(keep_inbox=False) | Cancel now, drain cleanup, repair and end its turn |
| wait_until_idle() | Wait for idle and an empty inbox |
| mount(plugin) | Use with async with for a temporary mount, or await a handle and call handle.aclose(); the plugin's instructions apply while mounted |
| compact() | Summarize completed history while idle or paused; return its record or None |
| state() | Export the immutable conversation at any time; during a turn it ends before the first tool call without a result |
| flush() | Await pending commits to the store; no I/O without a store |
| subscribe(transient=False) | Independent raw log subscription |
| events / turns | Current-turn execution buffers, released after terminal delivery |
| model_request_count | Number of local `ModelRequestedEvent` records across turns, including failed and cancelled requests. Provider transport retries share one request. On reopen, only requests in a restored in-progress turn carry over. |
| messages / usage / last(Event) | Retained working context, live-session usage and recent diagnostics |
| status | SessionStatus: IDLE, RUNNING, PAUSED, STOPPING, CLOSED |
| emit(event) | Admit a declared execution event or publish a transient notification |
| `approvals.request(call, reason)` | Ask for approval in the live session |
| `approvals.request_response(call, reason)` | Ask for approval and return the answer with its source and optional rationale |
| `approvals.allow(id, remember=False)` / `approvals.deny(id)` | Answer a pending approval. Set `remember=True` to grant future calls for the same action and scope |
| `approvals.revoke(id)` | Revoke a remembered grant |
| `approvals.pending` | Requests waiting for an answer, as [`PendingApproval`](#state-records) records |
| `approvals.grants` / `approvals.grant_for(tool, scope=...)` | Remembered grants, or the latest one for a tool name and scope, as [`ApprovalGrant`](#state-records) records |
| `async with approvals.responder():` | Keep questions of turns without an owning stream pending and announce them as `ApprovalNeededEvent` on `subscribe(transient=True)`; a closing stream hands its questions over |
| id / prompt | Session ID / instructions in force |
| tools | Read-only `SessionTools` mapping of currently visible tool names to definitions; `.names` returns a frozenset |
| inspection | Read live plugin, service and tool diagnostics with `snapshot()` and `explain_tool(name)` |
| plugin(PluginClass or recipe) | The current typed activation; raises `LookupError` unless exactly one matches and `SessionClosed` after closing |
| plugin_context | The restricted `SessionContext` view that plugins and hooks receive |
| scope | Advanced: resolve services in this session's scope (`session.scope[ToolRegistry]`); import container types from `harnessed.kernel` |
| control | Advanced: the SessionControl service for plugins and external UIs |
| log | Advanced: live SessionLog state owner, current-turn buffer and event catalog |

`from harnessed.sessions.log import SessionLog` exposes the injectable log
service for plugins. Applications read through the session views above.
`session.log` exposes the same data for plugins and integrations; prefer the
session views when both exist.

`SessionLog.request(request_id)` returns a submitted model request or `None`;
`request_finished(request_id)` checks completion within the current turn, and
`execution_pending(call_id)` checks whether a tool start still needs a receipt.
`included_observations(request)` returns retained observation sources, refs,
turn IDs, step numbers and message IDs using exact message provenance rather
than prompt text searches. See [automatic
observations](../guides/context.md#steering-observations-and-retrieval).

`observe(UserMessage(content), source=..., refs=())` accepts text or a tuple of
`TextPart` and `ImagePart` values in the message. A `PreStep` hook supplies snapshots
automatically; no model tool call is required. Text and images
share one recorded message and lifecycle. `LatestObservationOnly()` explicitly
keeps only the latest snapshot per source; otherwise snapshots remain unchanged
until compaction. `Compaction(keep_last_steps=5, ...)` retains five completed steps across turn
boundaries, including their full observations, plus unfinished/current context.

Await methods that perform durable writes. Closed handles raise SessionClosed.
SDK failures derive from `HarnessedError`, importable from `harnessed.errors`: operations
invalid in the current status raise `SessionStateError` (SessionClosed is one),
corrupt stored records raise `SessionFormatError`, a session store write that
exceeds `commit_timeout_seconds` raises `CommitTimeout`, and `on_max_tokens=FAIL`
raises `OutputTokenLimit`.

Catch `ConfigError`, `RecordError` and `SummaryError` as `ValueError`,
`DeclarationError` as `TypeError`, `LifecycleError` and `NetworkUnavailable` as
`RuntimeError`, `NotFoundError` as `KeyError`, `ProcessStartError` as `OSError`,
`CommandTimeout` and `SandboxTimeout` as `TimeoutError`, and `ExtraNotInstalled`
as `ImportError`.

See [session boundaries and restart behavior](../guides/sessions.md).

## Turn limits

Import `Limits` and `FinalStepPolicy` from `harnessed`. Pass
`Limits(*, max_steps=None, default_steps=None, token_budget=None, timeout_seconds=None, final_step=FinalStepPolicy.NONE)`
to `Agent(limits=...)`. `max_steps` and `token_budget` are ceilings: a run's
`max_steps=` and `token_budget=` may lower them but never raise them.

`default_steps` is the step limit of a run that passes no `max_steps=`; a run's
own value replaces it, up to `max_steps`. It cannot exceed `max_steps`.
`timeout_seconds` bounds the active time of each turn, without pauses and
without the time the session was closed. The token budget covers the whole
delegation tree. All numeric limits must be positive.

| Configuration | Run without `max_steps=` | `max_steps=10` | `max_steps=30` |
| --- | --- | --- | --- |
| No `Limits` | Unbounded | 10 | 30 |
| `Limits(max_steps=20)` | 20 | 10 | 20 |
| `Limits(default_steps=20)` | 20 | 10 | 30 |
| `Limits(default_steps=20, max_steps=25)` | 20 | 10 | 25 |

A turn records the limits it resolved when it starts, `timeout_seconds`
included. A turn that continues after an interruption keeps them, even if the
agent's `Limits` changed, and continues with the active time it has left.

List `BudgetHints(warn_at=0.8, summarize_at=0.95)` from `harnessed.plugins`
to warn the model and reserve the last fraction for a tool-free answer.
Thresholds must satisfy `0 < warn_at < summarize_at < 1`. See
[agent limits](../guides/sessions.md#set-limits-on-an-agent) for examples,
request reservations, estimation limits and stop reasons.

Step limits are opt-in.
Use `ReActLoop` for parallelism, tool timeouts and output retries.
Use `Context` for input tokens, output reserve, tool result length and compaction.
Per-run `max_steps=` and `token_budget=` configure a single turn.

`Limits(max_steps=8, final_step=FinalStepPolicy.SUMMARIZE)` reserves the last available
step for an action-free text summary. Import `FinalStepPolicy` from
`harnessed`; the default is `NONE`. The summary returns `MAX_STEPS` with
`completed=False`, respects per-run limits and produces only `result.text`, even
when the run requested structured output. See [reserved summaries](../guides/sessions.md#step-progress-and-a-reserved-summary).

## Model request options

`ModelRequest.append_message(message)` returns an extended request without
mutating it or adding to conversation history. Transform requests through
`PrepareRequest`. `ModelRequest.tool_requirement` takes a `ToolRequirement` from
`harnessed.models`: `auto()` (the default), `any_tool()`, `no_tool()` or
`tool(name)`, with its `mode` as a `ToolRequirementMode`. The PydanticAI adapter
sends it as the provider's tool choice and keeps `tools` unchanged.

When PydanticAI or the provider rejects a request because the model cannot force
a call, the adapter sends it again without the requirement and logs a warning.
See [require a tool for the next
step](../guides/tools.md#require-a-tool-for-the-next-step). There is no
`context=` run option, `ContextValue` helper, or public `DynamicContext`
service.

## RunSubmitter

Import `RunSubmitter` from `harnessed`. A session plugin declares `turns = needs(RunSubmitter)`.
`await self.turns.submit(content, **options)` admits a separate turn on that
session, with the same options and typed `RunHandle[T]` as `session.submit()`.
See [submitting from a plugin](../guides/plugins.md#submit-a-turn-from-a-plugin).

## RunHandle and RunStream

Import both from `harnessed.runtime.handles`. `await session.submit(...)` returns a
`RunHandle[T]` for one queued, executing or completed run. The session owns its
execution; the handle provides its identity, result and targeted cancellation.
`async with session.stream(...) as run` yields a `RunStream[T]`, a specialized
`RunHandle[T]` with live event observation installed before input admission.

| Member | Behavior |
| --- | --- |
| id | Identity of this run's submitted input |
| done() | Whether this run has completed, independently of observation |
| result() | Await the same `RunResult[T]` repeatedly; cancelling a waiter leaves execution intact |
| cancel() | Discard this queued run or abort its active turn, preserving other queued runs; completed runs are unaffected |
| async iteration (`RunStream` only) | Consume `StreamItem[T]` values once; the final event on normal exhaustion is `RunResultEvent[T]` |
| aclose() (`RunStream` only) | Close event observation without cancelling the run |

`RunHandle` has no async iteration or `aclose()` method. A `RunStream` can be
passed anywhere a `RunHandle` is accepted. One consumer owns its event iterator;
an exhausted or closed iterator does not replay events. Leaving the stream
context closes observation and its approval responder, while `result()` and
`cancel()` remain available. Closing the session fails unfinished runs with
`SessionClosed`. See [streaming](../guides/streaming.md) for delivery and error
semantics.

## RunResult and values

`harnessed.models` exports `SystemMessage`, `UserMessage`, `AssistantMessage` and
`ToolMessage`, the four frozen variants of `Message`. User and tool messages can
contain text and image parts. Role names describe provider messages, not which
person or plugin authored them. `ToolResult` is a tool's return value; a
`ToolMessage` is its corresponding message in model history.

A run provides `text`, `events`, `messages`, `usage`, optional `turn_id` and
`(ToolCall, ToolResult)` pairs in `tool_calls`. Check `completed` before using
`text`. Inspect `outcome` for execution and `stop_reason` for the final model answer. Passing `output=T` adds a validated `output` of type `T`; an
unstructured result's output is None.

See [structured answers](../guides/structured-output.md) for retry limits,
incomplete turns and restoration after a process restart. `PrepareOutput` from
`harnessed.hooks` lets a session-scoped plugin return `OutputDecision.DEFER` for
working steps and compose with `next_()` to enforce the declared contract after
completion. It runs after `PrepareRequest`, before output constraints and token
checks. Both native JSON and the reserved answer tool are deferred; the
effective request schema also controls validation.

The turn's declared output identity and ordinary correction limits remain
unchanged. `result.require_output()` returns that original value only after
successful turn completion. It raises `OutputUnavailable` with the stop reason
for incomplete work. For completed unstructured runs it returns None.

The `output` property remains available to inspect a validated value without
asserting completion. The [UI stream](../guides/streaming.md) carries
text/reasoning deltas, tool lifecycle, approval requests, status and one
terminal result; raw log subscriptions are separate. See [run and turn outcomes](../guides/streaming.md#runs-and-turns).

`ModelUsage` keeps input/output, cache-read/write, optional reasoning tokens and
optional cost separate. `input_tokens` includes the cache counters, and
`cache_write_1h_tokens` is the one-hour part of `cache_write_tokens`. `cost` is in
US dollars. Unknown optional counters remain unknown when combined.
Frozen values can be compared structurally; mapping values are deliberately
unhashable. See [immutable values and hashing](../concepts/values.md).

## Plugin authoring

Each name has one import home:

| Import from | Names |
| --- | --- |
| `harnessed` | What you write an agent or plugin with: `Agent`, `Session`, `Plugin`, `PluginConfig`, `PluginScope`, `PluginState`, `Service`, `SystemPrompt`, `Instructions`, `Skill`, `SkillSource`, `ToolContext`, `ToolError`, `FinalStepPolicy`, `tool`, `hook`, `needs`, `observes`, `Inject` |
| `harnessed.hooks` | The hook points a plugin subscribes to, their decision values and `Next` |
| `harnessed.events` | Recorded and transient events |
| `harnessed.models` | Messages, tool results and model values |
| `harnessed.sessions` | `SessionContext`, `SessionValue` and conversation state |
| `harnessed.skills` | `SkillCatalog` and its entries, the sources `SkillDirectory` and `SkillCollection` that `Skill.from_dir()` and `Skill.scan()` return, and `LoadedSkill`. The tools' selectors are on `SkillTools` from `harnessed` |
| `harnessed.sessions.log` | `SessionLog`, which stays in its own module because the event vocabulary must load without it |
| `harnessed.kernel` | The container and the bases for custom hook types: `Scope`, `Key`, `Waterfall`, `Bail`, `Emit` |

| API | Purpose |
| --- | --- |
| Plugin / @tool | Class-based reusable capability |
| Plugin.tool_search_description | Optional class attribute describing when to search this plugin's deferred tools. Used only in the [search directory](../guides/tool-search.md#before-the-first-search) |
| @tool(description="...") | The model-facing description; the docstring is never sent, and omitting it leaves the description empty |
| @tool(when=predicate) | Per-activation tool visibility and execution condition; synchronous predicates use Inject and mounted instance state |
| ToolSearch(eager=(), search=None, max_results=5) | Opt in to [tool search](../guides/tool-search.md) from `harnessed.plugins`. `eager` skips discovery for selected tools. |
| CodeMode(direct=()) | Call tools from [scripts](../guides/code-mode.md); in `harnessed.plugins.code_mode` |
| @tool(eager=False) | Plugin tools are direct without `ToolSearch` and deferred with it. `True` keeps a tool direct. |
| Annotated[T, ToolParameter(when=predicate)] | Per-activation parameter visibility and acceptance; requires a default, supports signature-derived arguments |
| @tool(metadata=(value, ...)) | Immutable application annotations keyed by exact type; no automatic model or persistence effect |
| @tool(chain=ToolChain.STOP_AFTER) | Run this tool, then skip remaining calls from the same model response; default CONTINUE |
| ToolResult(..., break_chain=True) | Request the same boundary dynamically; already-started parallel calls finish |
| Plugin[MyConfig] / config=MyConfig(...) | One frozen module-level model supplies runtime validation and the type of self.config |
| PluginState(factory) | Typed state freshly created before each mount's setup; available through cleanup |
| SessionValue(schema, key=..., default=...) | Typed conversation value persisted under a stable key; `get()`, `await set(value)`, `await update(change)`. From `harnessed.sessions` |
| name = needs(T) | Stable typed service binding and lifetime requirement; no duplicate needs entry |
| name = observes(T) | Nonblocking service-or-None binding; provider changes restart the activation |
| class Capability(Plugin, provides=True) | Publish the mount under the declaring class; provides=Key selects another key |
| Plugin.create_instance() | Customize fresh instance construction; defaults to replaying explicit constructor arguments |
| Plugin.instructions() | Synchronous provider of text, `Instructions`, or a tuple of sections derived from configuration. An empty tuple contributes no block |
| Plugin.skills() | Synchronous provider of `SkillSource` values, derived from configuration. `Skill.scan(files(__package__) / "skills")` selects the skill folders a package ships; filesystem paths must be absolute. See [skills a plugin brings](../guides/skills.md#skills-a-plugin-brings) |
| Plugin.executables() | Synchronous provider of `Executable(name, install=None)` values, the [commands](../guides/executables.md) the workspace must have before setup |
| Plugin.workspace() | Returns a [`Directory(*mounts)`](../guides/workspace-files.md) after setup for the initial sandbox snapshot. Import `Directory`, `Mount` and file sources from `harnessed.workspace` |
| Plugin.mcp_servers() | Synchronous provider of MCP recipes. Each activation owns its connections and remote tools. See the [MCP guide](../guides/mcp.md#bring-servers-with-a-plugin) |
| Plugin.setup(scope: PluginScope) / teardown(scope: PluginScope) | Async activation lifecycle; dependencies bind first and cleanup remains framework-owned |
| Plugin.scope | The activation's PluginScope for tools and hooks; raises on a recipe or finished activation |
| PluginScope | Concrete resource/registration view; enter, effect, provide, on, dispatch, register, lookup and owner_name |
| class Capability(Plugin, needs=(Backend,)) / Inject[T] | Temporal lifetime / per-call service resolution |
| @hook / Scope.hook | Typed observer, bail or waterfall extension |
| @hook(EventA, EventB, ...) | One handler accepting every listed event; shared priority and prepend options |
| ToolContext | Call, log, signal, cancelled, progress, emit, approve(reason), [call_tool](../guides/code-mode.md#call-tools-from-your-own-tool) |
| scope.register(install) / RegistrationState.active | Owned registration and lifecycle visibility |
| RegistrationState.activate() | Invoke an integration callback in its registration owner's ambient context |
| scope.effect(cleanup) | Owned idempotent sync/async cleanup |
| await scope.enter(manager) | Async context manager exited when the scope closes |
| Service(T, implementation) | Structural dependency registration |
| mount_plugin(recipe, services=...) | Typed test activation with cleanup; exported by harnessed.testing |

`class Files(Plugin[FilesConfig]): ...` inherits a typed constructor requiring
`config=FilesConfig(...)`; the model is validated when it is constructed. Missing,
non-model, mutable or mismatched configurations fail before activation. Plain
`class Observer(Plugin): ...` needs no config argument. Explicit feature constructors
may build the model internally while preserving their own typed signatures.
See [typed configuration](../guides/plugins.md#typed-configuration-without-duplicate-declarations).

Tool parameters supplied by the framework require `Inject[T]`, including
`Inject[ToolContext]`. An unmarked `ToolContext` is rejected at registration.
Declare stable service bindings with `needs` and `observes` from `harnessed`;
add `needs=(...)` for lifetime requirements without an attribute. Optional
fields are reported as `observes`. Callable `Inject` parameters bind values
without adding lifetime dependencies. Both fields are `ServiceView` descriptors.

Subclass `ServiceView[S, V]` and override `present(service)` to expose a
required service as a typed view, as `SessionValue` does; the binding remains a
lifetime requirement of the plugin. Higher-level `Plugin.setup()` and
`teardown()` require service fields instead of `Inject` parameters; standalone
kernel lifecycle injection remains available.

`session.tools.explain(...)` accepts a wire name or decorated tool method and
returns a frozen `ToolExplanation` distinguishing available, missing-service,
disabled and not-registered states through `ToolAvailability`. The explanation
includes the current `mount_id` where known. `disabled_reason` distinguishes a
false activation condition and an unreachable source. Import
`ToolDisabledReason`, `ToolExplanation`, `ToolOwnership` and `ToolAvailability`
from `harnessed.tools`.

Model-filled parameters become a strict Pydantic form; unknown fields and
invalid values fail before invocation. `@tool(params=MyParams)` uses a Pydantic
`BaseModel` subclass as the top-level argument schema and passes its validated
instance to the method's single non-injected parameter. Injected parameters
remain separate. See [parameter
objects](../guides/tools.md#pydantic-parameter-objects), [tools and
hooks](../guides/tools.md) and [composition](../guides/plugins.md).

`ToolPolicy` is a `Waterfall[Decision | Denial]`. `Denial(reason)` from
`harnessed.hooks` denies a call and sends `reason` to the model as the denied
tool result; `ToolPolicyAppliedEvent.reason` records it. `ToolPolicy`,
`ExecuteTool` and `ReviewToolResult` expose the captured `ToolInfo | None` as
`event.tool`; `event.tool.metadata.get(T)` returns `T | None`.
`event.matches(selector)` and `ToolInfo.matches(selector)` compare the captured
registration with an action enum member or decorated `@tool` method.
`ToolChain`, `ToolInfo` and `ToolMetadata` are exported by `harnessed.tools`.

The same hooks expose per-call `event.envelope: ToolEnvelope`.
`@tool(envelope=(M,))` merges Pydantic model fields into a tool's schema,
validates them and removes them before the callback; `ToolEnvelope.get(M)`
returns `M | None`.
`CallEnvelope(M, *, select=None, on_invalid=InvalidEnvelope.DROP, position=EnvelopePosition.LEADING)`
from `harnessed.plugins`, with both enums from `harnessed.tools`, adds `M` to
every selected tool, including other plugins', MCP and external tools, for the
plugin's lifetime; it builds on
`ToolRegistry.envelope(M, *, select, on_invalid, position, owner)`.

`TRAILING` places the fields after the tool's parameters instead of before them.
`envelope_value(call, M)` from `harnessed` reads `M | None` from a call's raw
arguments without raising. See [tool call
envelopes](../guides/tools.md#tool-call-envelopes) and [envelopes for every
tool](../guides/tools.md#envelopes-for-every-tool). Skipped calls have
`ToolStatus.SKIPPED` and retain their model-history pairing.

### Step actions

`PreStep`, `DecideStep` and `PrepareRequest` expose `step` and an optional
`StepBudget(turn_id, step, max_steps, final_step)`. On bounded turns,
`remaining_steps` includes this step. `is_last_step` means one remains.
`last_tool_step` marks the last opportunity for tools. `is_final_step` marks a
reserved summary, which keeps tool definitions for [prompt caching](../guides/tools.md#prompt-caching)
and sets `ToolRequirement.no_tool()`.

`BeforeNextStep` runs before additional steps, including after resume.
Return a `TurnOutcome` to stop or `None` to defer.

`PreStep` filters queued input via `StepDecision`. `StepDecision.reject()` ends
the turn. Supply snapshots through `session.observe()` for compactable history.

[`DecideStep`](../guides/plugins.md#choose-the-next-step) is a `Waterfall[StepAction]`
from `harnessed.hooks`. It runs after input and observations, except for reserved summaries.

- `UseModel(model)` selects one `Model` for this step. `UseModel()` defaults to the session model.
- `CallTools((call, ...))` runs a nonempty `ToolCall` batch with fresh IDs as one step.
  `PrepareRequest` visibility and requirements, validation, approvals and scheduling
  apply. The runtime skips `PrepareOutput` and `StreamModel`. Resume continues
  recorded calls without repeating selection.

`StreamModel` from `harnessed.hooks` is a
`Waterfall[AbstractAsyncContextManager[ModelStream]]` around the agent loop's model
transport. It exposes `session: SessionContext`, the transport-ready
`request: ModelRequest`, selected `model: Model` and `request_id: str`. Return an
unentered context manager to wrap or replace the default `model.stream(request)`.
It runs after request admission, budget checks and image resolution; use
`PrepareRequest` for request changes. The runtime retains stream consumption,
usage, diagnostics and assistant/tool event handling. Standalone model calls and
compaction requests bypass this hook. See
[stream middleware](../guides/models.md#wrap-or-replace-an-agent-model-stream).

`PriceUsage` from `harnessed.hooks` is a `Waterfall[ModelUsage]` dispatched before
each agent-loop, compaction or [decision](../guides/autopilot.md) request's usage is
recorded, including partial usage of interrupted requests. It exposes `usage: ModelUsage`,
`model: ModelInfo | None` and `purpose: UsagePurpose`. Return the usage from
`next_()` or a copy with a `cost`; the recorded cost stays fixed. `model` is `None`
when a custom summarizer reports no model in its `Summary`.

## Event classes and data

Import event classes from `harnessed.events`, such as
`from harnessed.events import CompactionAppliedEvent, TextDeltaEvent`.
Use them directly in annotations, hooks and patterns, for example
`@hook(CompactionAppliedEvent)` and `case TextDeltaEvent(text=text)`.
`TurnEndedEvent` records the turn outcome.
`RunResultEvent[T]` from `harnessed.events.stream` carries the assembled result at the end of a UI stream.
Every event has an explicit namespaced `type` discriminator.
See [events and schemas](../guides/events.md).
The [event reference](events.md) lists every built-in event, its discriminator
and whether it appears in the session log or the UI stream.

From `harnessed.events.stream`, `StreamEvent[T]` describes the built-in UI union and `StreamItem[T]` includes the
application extension bases. Use `@event` from `harnessed` with a `StrEnum` tag
to define frozen dataclasses extending `RecordedEvent`
or `TransientEvent` and list them in the class-level `Plugin.emits` tuple.
The plugin exposes each original class under its name for matching and
hooks. See [declarations and static typing](../guides/events.md#declare-application-events).
`EventRegistry` from `harnessed.events.registry` is the session-local catalog
of event classes by tag; a live session exposes it as `session.log.registry`.

### Stored images

`harnessed.models` exports `AssetRef` and `ImageReference` alongside `ImagePart`.
`ImageReference(asset, detail=ImageDetail.AUTO)` is a content part usable in user
messages, tool results and observations. `session.assets.put(data, media_type=...)`
stores bytes and returns an `AssetRef`; `session.assets.read(ref)` returns verified
bytes. Inline image data URLs are stored automatically on standard event admission.
Use `await session.log.resolve_request(request)` when replaying a recorded request
directly through a model; the agent loop resolves images automatically.
See [session image storage](../guides/sessions.md#image-assets-and-memory) for
cache bounds, self-contained snapshots and ownership.

The image API has three explicit boundaries:

| Audience | Public contract |
| --- | --- |
| Applications and plugins | `AssetRef`, `ImageReference`, `session.assets.put(...)`, `session.assets.read(...)` |
| Manual replay and inspection | `session.log.assets`, `await session.log.resolve_request(request)` |
| Application persistence | `SessionState.from_json(payload)`, `result.state`, `session.state()`, `state.to_json()` |

`session.assets` and `log.assets` are read-only references to the same backend;
applications can store/read content but cannot replace session storage in place.
`AssetRef.verify(data)` raises `ValueError` on a size or digest mismatch.
Snapshots carry verified image bytes and referenced spill contents. A later live
session creates its own resource containers.

Cache controls and concrete memory stores are internal; the application owns
storage of the exported snapshot. `File` and `Image` are attachment descriptors
supplied to `run`/`steer`; their conversion methods are internal too. Use the
public operations above rather than reaching into those implementations.

## SessionState

`SessionState` is exported from `harnessed.sessions`. `state=None` starts a
conversation without history. `SessionState.from_json(str_or_bytes)` validates
the conversation and its resources. It ignores unknown fields and fills missing
optional fields with their defaults. `state.to_json()` returns an unversioned
JSON string.

State contains retained history and provenance, plugin session values,
compaction metadata, parent/child references and terminal child receipts, and
referenced image/text resources. It contains no runtime handles, queued turns,
Python validators, approval grants or historical request/event archive.
`SessionState.from_messages(messages, assets=())` builds a state holding only
the given messages, outside any recorded turn, from an application-owned
history.

`RunResult.state` captures that result's terminal boundary independently of later
turns. Imported state opens idle and never re-executes recorded tool calls.
`session.state()` works whenever the session is open, including while a turn is
running or paused. It stops before the first tool batch with a missing result.
Use a [session store](../guides/sessions.md#persist-sessions-with-a-store) to
resume unfinished work.
Reuse the same immutable state for independent continuations. See
[the session guide](../guides/sessions.md) for compaction and application storage.


## Compaction policy and services

`ContextMeter` from `harnessed.context` is a session service. Plugins declare
`needs(ContextMeter)` and call `await meter(request)` to get the
`ContextState` (input tokens, reserved output, effective window, turns since
compaction, `ratio`) that compaction triggers receive. It counts with the
session's `TokenCounter`.

`Context(compaction=...)` accepts two policies from `harnessed`:

- `Compaction(...)` replaces earlier history with a handoff from the session's model,
  the provider's native compaction, another model or your own summarizer.
- [`ServerSideCompaction(threshold_tokens=100_000)`](../guides/compaction.md#server-side-compaction-with-openai-responses)
  requests compaction during generation. The threshold is a required positive
  integer. With the default `fallback=None`, an unsupported adapter raises
  `ConfigError` at session opening. Manual compaction returns `None`.
  Pass `fallback=Compaction(...)` to allow local summaries for unsupported
  models, local budget pressure, overflow recovery and manual compaction.

`Compaction` accepts these keyword arguments:

| Argument | Default | Contract |
| --- | --- | --- |
| `trigger` | `at_ratio(0.8)` | Synchronous `ContextState -> bool`. `at_ratio(at, fallback_tokens=None)` compares a ratio that includes reserved output and adds an optional absolute trigger for unknown windows; `every_turns(n)` counts turns. |
| `native` | `False` | Use the session model's own compaction if it implements `SupportsNativeCompaction`; otherwise a written handoff. |
| `tool` | `False` | Offer the model `compact_context`, which compacts before its next step. |
| `model` | `None` | Harnessed `Model` or model name that reads the history as text; omission asks the session model in its own conversation. |
| `prompt` | `None` | Request for the handoff, or sync/async `CompactionContext -> str` factory; omission uses `DEFAULT_COMPACTION_PROMPT`. |
| `summarizer` | `None` | Custom `Summarizer`; mutually exclusive with explicit `model` and `prompt`. |
| `keep_last_steps` | `2` | Positive count of completed model/tool steps retained across turns. |
| `keep_user_tokens` | `20_000` | Limit for earlier user messages kept word for word, at most a tenth of the input or target. |
| `target_ratio` | `None` | Finite fraction in `(0, 1]` for the whole input after compaction; requires a known window. |
| `target_tokens` | `None` | Positive absolute whole-input target; mutually exclusive with `target_ratio`. |
| `max_summary_tokens` | `None` | Positive strict summary-text ceiling, measured by the session counter. |

Models can implement the optional `SupportsServerSideCompaction` protocol from `harnessed.models`.
The `supports_server_compaction` property reports support without a network call.
On supporting models, `prepare_server_compaction(request, *, threshold_tokens)`
returns a `ModelRequest` with provider settings and the effective replay window.
The adapter owns opaque response
state and its replay. The session keeps the original messages for recovery.

Models can also implement `SupportsNativeCompaction` from `harnessed.models`.
`supports_native_compaction` reports support without a network call.
`await model.compact(request)` returns a `ModelResponse` whose message replaces the
request's messages. Its `provider_state` holds what the provider reads back, and its
content a readable summary or a note that only this model can read the result.
`CompactionAppliedEvent.provider_state` records it.

Import `CompactionPrompt`, `DEFAULT_COMPACTION_PROMPT` and `CompactionContext`
from `harnessed.context.compaction`. Import `CompactionRequest`, `Summary` and
`Summarizer` from `harnessed.context`:

```python
async def summarize(self, request: CompactionRequest) -> Summary: ...
```

`CompactionContext` contains `history_to_compact`, `retained_context`, `instructions`,
`state` and resolved `target_tokens`. `CompactionRequest.max_summary_tokens` is the
runtime's finite text budget after reserving space for any plugin notes.
Results must be complete `Summary(text, usage=None)`
values; output is never truncated to fit. One further summarization attempt is
permitted. Targets are best effort; hard request budgets remain mandatory.

Plugins use `PrepareCompaction` from `harnessed.hooks` to contribute optional
summary prefixes with `event.add_note(key=..., text=..., min_summary_tokens=1)`.
`CompactionAppliedEvent.accepted_note_keys` reports which contributions were
committed. See the [compaction guide](../guides/compaction.md#add-a-plugin-handover-note)
for budgeting and lifecycle.
