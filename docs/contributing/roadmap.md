# Roadmap

The [SDK reference](../reference/sdk.md) and topic guides describe implemented
behavior. The initial release includes plugin composition and per-mount state,
typed tools and hooks, fixed instructions and dynamic context, optional providers,
explicit conversation state and live controls, structured output, streaming and custom events,
approvals, skills, compaction, spill, tracing hooks and offline testing.
An optional [OpenTelemetry integration](../guides/tracing.md) now exports runtime
spans to Phoenix, Langfuse and other OTLP collectors.

The following additions remain outside the current release scope. They are
candidates for discussion, not committed APIs or release dates.

## Hook and library tracing

The public `harnessed.tracing` facade, ambient library tracing and opt-in hook
invocation spans are implemented; see the [tracing guide](../guides/tracing.md).
The neutral Kernel instrumentation boundary preserves the standalone Kernel's
dependency rules. Automatic hook source-location caching and optional duration
filtering in the OTel export pipeline, preserving parents of visible children,
remain proposals.
Library function tracing via `@traced` and `record(...)`, including source
metadata cached at decoration, is implemented in the public facade.

## Conversation state follow-ups

Applications own persistence through a `SessionStore` and explicit
`SessionState` values; see the [session guide](../guides/sessions.md). Candidates:

- Store a tool result once. A tool result currently appears in its
  `ToolCallFinishedEvent` entry and again in the next request, unless that
  request references it by ID.
- Reference a contiguous range of the snapshot history from a model request
  instead of listing each message ID.
- Add a typed `commit.messages` projection, so handlers need not map
  `InboxAddedEvent` and `AssistantMessageEvent` themselves.
- Application-supplied blob storage for large resources; current snapshots
  and journal entries include their image and spill bytes. Each resource is written once, with
  the snapshot or with the journal entry that first stored it.

The optional [MCP client](../guides/mcp.md) now exposes tools over stdio and
Streamable HTTP. Resources, prompts, sampling, elicitation and live catalog
refresh remain future candidates.

## Subagents

[Subagents](../guides/subagents.md) support delegation until completion and owned
background tasks with spawn/status/send/wait/cancel controls, on-demand child reports,
isolated logs, routed approvals and cleanup. The default depth limit permits direct
children only; applications can explicitly raise it. The feature accepts a small core factory protocol rather than
importing the application-level `Agent` into its plugin.

Automatic cross-process continuation,
structured delegation outputs and shared tree-wide spending limits remain future
candidates. Existing per-turn token budgets are step-boundary limits.

## Skills

`allowed-tools` frontmatter is retained as metadata and currently grants no
permissions. Whether and how to enforce it remains a separate design question.
Applications can trigger skills through existing tools, steering or request hooks;
a dedicated user-invocation API is deferred until a concrete application needs it.
YAML parsing is already implemented through the optional `harnessed[skills]` extra.

Further interoperability work could add fixtures shared with the upstream
reference validator and opt-in discovery diagnostics that skip malformed skills
without preventing a session from opening. Resource enumeration could have
explicit limits for large skill directories. Retaining the skill's base directory
alongside loaded instructions across compaction would also preserve the context
needed to resolve relative script and asset paths. A skill could also enable tools
of its plugin once it is loaded. These remain proposals.

## Extensions

[Extensions](../guides/extensions.md) let an agent load, replace and unload plugins
it writes. The feature is experimental and lives in `harnessed.experimental`.
`SessionMounts`, the service behind it, stays internal until the feature leaves
that package. Procedures such as keeping versions in Git or reading a session's
own journal belong in skills or in extensions the agent writes, not in the SDK.
Candidates:

- Try a candidate extension in a child session, so the parent conversation keeps
  its cached prompt prefix until the finished version is loaded.
- Run extension code in a separate process. It currently shares the application's
  process and privileges.
- Custom events in extensions, by allowing a reloaded class to replace an event
  declaration with an identical schema.
- A fixed dispatch tool for extension tools, which keeps the tool catalog stable
  at the cost of native tool schemas.

## Composition follow-ups

`Harness` takes an explicit plugin list, and `Agent` is a shorthand over it. The
model, system prompt, approvals, context strategy and loop fill slots. A `Loop`
decides the steps of a turn through `ActiveTurn`, and the step itself stays
with the engine. A `ContextStrategy` shapes requests and answers overflows.
Candidates:

- Recording a summary from a custom context strategy. Only `Context` writes
  `CompactionAppliedEvent` records today, through a compaction engine that is
  not a public building block.
- Loops that replace the step, for example to call several models in one step.
  Today a loop chooses the steps and the engine runs each one.

Tool visibility and tool execution stay hooks (`PrepareRequest`, `ExecuteTool`),
because replacing the executor would also replace approval checks and tool
records.

## Decision model follow-ups

A decision model fills the model slot and answers a step by picking a tool or
the output type. Candidates:

- A model behind a decision model. A step that raises `HandOffError` ends the
  turn today. A model slot that lists several models could give the step to the
  next one and record which model answered and why the first one left it.
- A choice that stands for a value other than its string, so a tool receives
  the object a plugin offered instead of looking it up.
- A turn without an output type. The model would need a way to end the turn
  without text, such as an option that declines every tool.

## Realtime follow-ups

`Realtime` fills the model slot with a realtime speech model through the regular
loop; see [realtime speech](../guides/realtime.md). Candidates:

- Record an interrupted reply as heard, cut at the `played_ms` the application
  reports, instead of in full.
- Images in user messages, and tools that keep running while the model speaks,
  such as Gemini Live's non-blocking calls.
- WebRTC sessions, where the browser carries the audio and the server attaches
  to the provider's call for the conversation and tools.
- Record a reply the provider started for a spoken turn that ended without a
  transcript.
- Update instructions and tools in place, where a provider supports it, instead
  of opening a new connection.

## Application-level scope

UI applications, RAG and evaluation systems are not part of the initial SDK scope.
Concrete consumers should establish their requirements before adding framework APIs.

## Compaction configuration and measurements

The [compaction API design](compaction-api.md) is implemented. See the
[compaction guide](../guides/compaction.md) for prompts, model selection, step
retention, budgets and lifecycle measurements. Semantic triggers, token-based
retention, background summarization and provider-native compaction remain future
work. An automatic occupancy target still requires workload measurements.

## Instruction factory callbacks

`Instructions.from_factory` requires an asynchronous callback returning text.
Configuration-only synchronous content is returned by `Plugin.instructions()`.
The proposal to also accept synchronous session-context factories remains
undecided. Supporting both would be a small convenience addition; it should retain
explicit typing and the existing once-per-session rendering semantics.

## Questions from tools

Tools can ask for approval mid-call with `ToolContext.approve`. Free-text
clarifying questions from inside a tool are deferred; today a tool returns its
question and the turn ends, so the user answers in the next run.

## Decisions that are already settled

- Tools are plugin methods, and loop policies are plugins. There is one public
  tool-registration path.
- `Agent.run()` is available. Synchronous tools, dynamic-context callbacks and
  approvers are supported; synchronous tools run in a worker thread.
- Applications compose their own agents from plugins. There are no built-in
  presets, legacy facade aliases or native provider clients to restore.
- `Agent` adds no capability to `Harness`: each argument places one plugin, and
  `agent.describe()` lists all of them, including the token counter and the
  skill tools. The session log, tool registry and system prompt store are the
  fixed vocabulary and are not listed.
- SDK failures, including `ToolNameConflict` and `ContextBudgetExceeded`, derive
  from `HarnessedError` and are importable from `harnessed.errors`.
- Provider context windows come from native profile metadata or explicit
  configuration. There is no duplicate hard-coded model table.

Future work should build on these contracts rather than reintroducing superseded
API sketches. Historical planning and completed review findings remain in Git history.
