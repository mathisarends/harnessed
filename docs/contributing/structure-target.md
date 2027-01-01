# Ownership and composition boundaries

| Layer | Responsibility |
| --- | --- |
| `kernel.dependencies` | Typed stable dependency descriptors |
| `kernel.declarations` / `spec` | Repeatable recipe construction; normalized requirements and observations |
| `kernel.plugin` / `scope` | Scoped binding visibility, activation replacement and owned cleanup |
| `models` | Provider-independent request, message, usage and diagnostic contracts |
| `events` | Domain event values and their enums, independent of runtime orchestration |
| `sessions` | Session log, stored messages and checkpoints, stores and the live control and inbox services |
| `sessions.projections` | Read models of approvals, child sessions, control state, inbox, requests and turns |
| `tools` | Declarative recipe references and activation-bound prepared calls |
| `prompts` | Explicit instruction coverage, placement, rendering and runtime context delivery |
| `output` | Structured output contracts, validation and retries |
| `output.result` | Typed turn result and result assembly from recorded events |
| `plugin` | Generic typed configuration and frozen instances, independent event declarations, normalized prompt contributions |
| `approvals` | Approval policy, responders, session decisions and stream waits |
| `children` | Child session contracts, execution, supervision and reports |
| `context` | Context budgets, token measurement, compaction and tool output limits |
| `filesystem` | `Filesystem` service protocol, its local implementation and the search fallback |
| `shell` | `Shell` and `SupportsBackgroundCommands` service protocols, process handles and their local implementation |
| `hooks` | The agent loop's hook points and the public catalog of every domain's hook points |
| `runtime.composition` | Ordered plugin lists, slot conflict detection and static descriptions |
| `agent.py` | Resolve composition before collecting contributions and creating sessions |
| `testing.plugins` | Model-free typed mounts with fake services and cleanup |

The table runs roughly from the lowest area to the highest.
`.smelt/architecture.yml` groups these areas into layers and enforces their order. The kernel remains standard-library-only. Higher layers use its public
facade. The execution loop and session orchestration stay internal to `runtime`.
Applications use the SDK root.

The root SDK declares its public API with direct re-exports and `__all__`. Event
consumers import the explicit `harnessed.events` facade. Internally, each domain
owns its recorded and transient events. `events.unions` assembles the catalog of
recorded events; `events.live` assembles the live catalog, including the
terminal result event. `events.stream` defines the public UI union.

Keeping these catalogs separate lets result validation use the catalog of
recorded events without a dependency cycle through the terminal event.
`runtime.streaming` projects records for UIs; `approvals.stream` owns live
approval waits. Neither mechanism belongs to the event vocabulary. See
[implementation decisions](plugin-recipes.md) for recipe and activation
ownership and [Smelt policy](smelt.md) for their executable constraints.
