# architecture/import-cycle

Import cycles between architecture nodes or explicitly selected concrete modules.

- **Category:** architecture
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Keep imports acyclic: move shared code into a module both sides can import

## Why

Cycles mean two parts can only be understood, tested and changed together. They also cause import-order bugs at runtime, unless one edge is imported only under `if TYPE_CHECKING:`; such cycles are marked `(type checking only)`. Imports that other rules already forbid (architecture/forbidden-layer-dependency, architecture/cross-feature-import, architecture/composition-root-leak) and outbound imports from declared wiring are left out, so a cycle report means the cycle is built entirely from ordinary allowed dependencies. Existing features/layers/siblings scopes aggregate nodes and do not prove a connected concrete runtime module cycle. The opt-in modules scope uses exact resolved modules; its witness prefers runtime edges when a runtime cycle exists. witness_edges records each selected edge's runtime or type-checking phase. Runtime here means outside TYPE_CHECKING, including deferred imports; it does not prove eager import-time failure. type_checking_cycles: ignore excludes annotation edges from cycle analysis while other boundary checks can still include them. Defaults and existing finding identities are retained.

## Bad

```python
# billing/application/invoices.py
from gateway.features.voice.application import calls
# voice/application/calls.py
from gateway.features.billing.application import invoices
```

## Good

```python
# voice/application/calls.py publishes an event;
# billing/application/invoices.py subscribes to it.
```

## How to fix

Break one edge of the cycle: extract the shared piece into a module both can import, invert one dependency behind an abstraction, or merge the parts.

## Config

- `architecture.import_graph.cycles`
- `architecture.import_graph.type_checking`
- `architecture.import_graph.type_checking_cycles`

Explain it in the terminal with `smelt explain architecture/import-cycle`.
