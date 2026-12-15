# api/foreign-reexport

A package initializer re-exports a name defined outside its package.

- **Category:** api
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** warning
- **Automatic fix:** none; repair by hand
- **Guide:** Re-export only names defined inside the package
- **Smell:** A package initializer re-exports a name whose defining module lies outside that package.
- **No smell:** Unexported imports, composition roots, wiring modules, guarded or rebound imports and third-party sources are not reported.
- **Fix:** Import the names from their owning package where they are used, or export them from a package that contains the defining module.

## Why

A package initializer is the public API of the code below it. Re-exporting a sibling's or parent's name gives it a second import path that the owning package does not control: callers couple to the forwarding package, and a move in the owner breaks them through a module they never chose. The opt-in rule checks unconditional relative and absolute from-imports in production __init__.py files whose source module is a project module outside the initializer's package. A name counts as a re-export when a static __all__ lists it or a same-name alias marks it; renamed imports count through __all__. Composition roots and declared wiring modules assemble names they do not own and are skipped, because architecture/composition-root-leak guards their importers. Guarded or rebound bindings, star imports, dynamic export lists and third-party sources are outside its inference.

## Bad

```python
# app/assembly/__init__.py
from ..rtc.router import router as rtc_router
from ..tools import agent_server

__all__ = ["agent_server", "rtc_router"]

# app/server.py
from .assembly import agent_server, rtc_router
```

## Good

```python
# app/server.py
from .rtc.router import router as rtc_router
from .tools import agent_server
```

## How to fix

Import the names from their owning package where they are used, or export them from a package that contains the defining module. When the module assembles the application, declare it as the composition root or a wiring module instead. Check published import paths and import cycles before removing a re-export.

## Config

- `rules`
- `architecture.composition_root`
- `architecture.wiring`

Explain it in the terminal with `smelt explain api/foreign-reexport`.
