# Implemented ownership and composition boundaries

The plugin-recipe design is implemented. Future API proposals belong in
[the roadmap](roadmap.md), rather than this description of current boundaries.

| Layer | Responsibility |
| --- | --- |
| `kernel.dependencies` | Typed stable dependency descriptors |
| `kernel.declarations` / `spec` | Repeatable recipe construction; normalized requirements and observations |
| `kernel.plugin` / `scope` | Scoped binding visibility, activation replacement and owned cleanup |
| `models` | Provider-independent request, message, usage and diagnostic contracts |
| `events` | Domain event values and their enums, independent of runtime orchestration |
| `sessions` | Session log, snapshots, journal, stores and the live control and inbox services |
| `sessions.projections` | Read models of approvals, child sessions, control state, inbox, requests and turns |
| `tools` | Declarative recipe references and activation-bound prepared calls |
| `prompts` | Explicit instruction coverage, placement, rendering and runtime context delivery |
| `output` | Structured output contracts, validation and retries |
| `output.result` | Typed turn result and result assembly from durable records |
| `plugin` | Generic typed configuration and frozen instances, independent event declarations, normalized prompt contributions |
| `approvals` | Approval policy, responders, session decisions and stream waits |
| `children` | Child session contracts, execution, supervision and reports |
| `context` | Context budgets, token measurement, compaction and tool output limits |
| `filesystem` | `FilesystemBackend` service protocol, its local implementation and the search fallback |
| `shell` | `ShellBackend` and `BackgroundShellBackend` service protocols, process handles and their local implementation |
| `hooks` | The agent loop's hook points and the public catalog of every domain's hook points |
| `runtime.composition` | Ordered plugin lists, slot conflict detection and static descriptions |
| `agent.py` | Resolve composition before collecting contributions and creating sessions |
| `testing.plugins` | Model-free typed mounts with fake services and cleanup |

The table runs from the lowest layer to the highest; `smelt.yaml` enforces the
order. The kernel remains standard-library-only. Higher layers use its public facade.
The execution loop and session orchestration stay internal to `runtime`. Applications use the SDK root.
The root SDK declares its public API with direct re-exports and `__all__`.
Event consumers import the explicit `harnessed.events` facade. Internally, each
domain owns its durable and transient events. `events.unions` assembles the
durable catalog; `events.live` assembles the live catalog, including the terminal
result event. `events.stream` defines the public UI union. Keeping these catalogs separate lets result validation
use the durable codec without a dependency cycle through the terminal event.
`runtime.streaming` projects records for UIs; `approvals.stream`
owns live approval waits. Neither mechanism belongs to the event vocabulary.
See [implementation decisions](plugin-recipes.md) for the concrete ownership and
fragment rules and [Smelt policy](smelt.md) for their executable constraints.
