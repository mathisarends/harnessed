# Roadmap

These are proposals for discussion. The [SDK reference](../reference/sdk.md)
and topic guides describe supported behavior.

## Hook and library tracing

Consider caching hook source locations and filtering exported spans by
duration while preserving the parents of visible children. See
[tracing](../guides/tracing.md) for the instrumentation boundary.

## Conversation state follow-ups

Applications own persistence through a `SessionStore` and explicit
`SessionState` values; see the [session guide](../guides/sessions.md). Candidates:

- Store a tool result once. A tool result currently appears in its
  `Tool.CallFinishedEvent` entry and again in the next request, unless that
  request references it by ID.
- Reference a contiguous range of the snapshot history from a model request
  instead of listing each message ID.
- Add a typed `commit.messages` projection, so handlers need not map
  `Inbox.AddedEvent` and `Message.AssistantEvent` themselves.
- Application-supplied blob storage for large resources; current snapshots
  and journal entries include their image and spill bytes. Each resource is written once, with
  the snapshot or with the journal entry that first stored it.

## MCP

Consider resource and prompt discovery and live catalog refresh for the
[MCP client](../guides/mcp.md).

## Subagents

Potential additions include cross-process continuation, structured
delegation outputs and monetary spending limits across a tree of
[subagents](../guides/subagents.md).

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
  `Compaction.AppliedEvent` records today, through a compaction engine that is
  not a public building block.
- Loops that replace the step, for example to call several models in one step.
  Today a loop chooses the steps and the engine runs each one.

Tool visibility and tool execution stay hooks (`PrepareRequest`, `ExecuteTool`),
because replacing the executor would also replace approval checks and tool
records.

## Distinguish event producers

[Plugin event patterns](../guides/events.md#declare-application-events) identify
event classes. Two plugins can emit the same class, and multiple instances
of one plugin share its event types. A future stream view could capture the
emitting activation at publication time for applications that need to tell
these producers apart. The event registry alone cannot identify the sender.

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

## Application-level scope

Use concrete requirements from UI, retrieval and evaluation applications
to guide additions to the SDK.

## Compaction configuration and measurements

The [compaction API design](compaction-api.md) is implemented. See the
[compaction guide](../guides/compaction.md) for prompts, model selection, step
retention, budgets and lifecycle measurements. Semantic triggers, token-based
retention, background summarization and additional native compaction adapters remain future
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
