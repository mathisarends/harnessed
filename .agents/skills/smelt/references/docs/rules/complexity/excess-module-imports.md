# complexity/excess-module-imports

A module imports more project modules than its policy allows.

- **Category:** complexity
- **Activation:** policy — Enabled when style or a package override sets module_import_exemptions. Enable by rule setting or --select to check the built-in default.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Keep project imports per module within the limit; split modules by responsibility

## Why

Many independent project dependencies can signal that a module coordinates too many responsibilities. Unlike api/excess-package-import-paths, this review counts distinct direct target modules across every project root package, without requiring a contract on each target package. Repeated imports and multiple symbols from one module count once. Facade re-exports count at the facade path used by the caller, not at their defining modules. Standard-library and third-party imports never count; TYPE_CHECKING imports follow the existing architecture.import_graph.type_checking policy. Initializers and declared composition roots are exempt by default. This is a design hint, not proof of excessive coupling; reducing imports alone does not simplify a design.

## Bad

```python
# app/client.py
from app.users.read import Read
from app.users.write import Write
from app.billing.pay import Pay
```

## Good

```python
# app/client.py, after deliberate facade review
from app.users import Read, Write
from app.billing import Pay
```

## How to fix

Split a cohesive responsibility into its own module or depend on deliberate package facades. Review import cycles and initializer side effects before adding re-exports. No automatic rewrite is performed. Enable it with rules: {complexity/excess-module-imports: {severity: hint, max: 15}}; max defaults to 20, zero is supported, and an entry in a style override's rules refines it for that package. module_import_exemptions defaults to [facades, composition_root]; [] checks both.

## Config

- `style.module_import_exemptions`
- `overrides`
- `rules`
- `architecture.composition_root`
- `architecture.import_graph.type_checking`

Explain it in the terminal with `smelt explain complexity/excess-module-imports`.
