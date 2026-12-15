# api/forbidden-symbol-import

A consumer imports a name outside its public entry point contract.

- **Category:** api
- **Activation:** policy — Enabled when a package restricts named imports from a public entry point for specific consumers.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Use only the public names allowed for this consumer
- **Smell:** A consumer reaches beyond the subset of a facade it needs.
- **No smell:** When the responsibility belongs to this consumer, update its contract with the owner.
- **Fix:** Use an allowed operation or move the responsibility to the owning module.

## Why

A facade can serve several consumers with different responsibilities. Restrict exact public entries to a set of exported names per consumer. Direct named production imports, including relative imports, are checked before local aliasing. The facade resolver follows unambiguous definitions and static re-exports. Module imports, star imports, dynamic attributes and unresolved or module-valued exports supply no symbol evidence. All other boundaries still apply.

## Bad

```python
from app.auth.api import CookieSettings as Settings
```

## Good

```python
from app.auth.api import current_user as principal
```

## How to fix

Use an allowed name or ask the facade owner to expose the operation the consumer needs.

## Config

- `architecture.packages.<name>.symbols`
- `architecture.packages.<name>.public`
- `architecture.import_graph.type_checking`

Explain it in the terminal with `smelt explain api/forbidden-symbol-import`.
