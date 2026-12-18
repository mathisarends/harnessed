# architecture/forbidden-importer

A module imports a dependency reserved for other direct importers.

- **Category:** architecture
- **Activation:** policy — Enabled when architecture.importers specifies who may directly import a dependency.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Import restricted dependencies directly only in their declared adapters
- **Smell:** A caller bypasses the module that owns the dependency.
- **No smell:** If ownership changed, update the exact importer and its reason in the policy.
- **Fix:** Call a permitted adapter or move the integration there.

## Why

A shared layer can contain an adapter and its clients. Only the adapter needs to know the SDK. Match a dependency and its descendants by whole dotted segments on direct production imports, including local imports and resolved literal loaders. With only, a module name is exact and a trailing .** includes its subtree. An empty list forbids all direct callers. A named policy can govern several dependencies listed under dependencies. All matching policies apply independently of other boundaries; with indirect: allow, layers that reach the dependency only through an allowed importer need no third-party grant.

## Bad

```python
# app/skills/other.py
from yaml import safe_load
```

## Good

```python
# app/skills/other.py
from app.skills.files import read_document
```

## How to fix

Route the operation through a permitted module, or move the dependency-specific code into that module.

## Config

- `architecture.importers`
- `architecture.import_graph.type_checking`

Explain it in the terminal with `smelt explain architecture/forbidden-importer`.
