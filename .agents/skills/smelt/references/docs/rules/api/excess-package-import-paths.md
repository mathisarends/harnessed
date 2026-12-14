# api/excess-package-import-paths

One caller spreads a package API across several import paths.

- **Category:** api
- **Activation:** policy — Enabled when a package API sets min_imports_to_bundle.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Import a package's API through its facade instead of several submodule paths

## Why

Repeated imports of neighboring implementation modules can indicate a missing package API. This is an opt-in design hint, not proof of poor architecture. Count distinct target modules per source file and contracted package, including its facade when mixed with implementation imports, not statements, symbols, or imports across the whole repository. Findings include missing static exports and a cycle witness for the proposed caller/facade edges. Known cycles block bundling advice. No-cycle-found covers only explicit runtime imports; dynamic imports and implicit package initialization remain unproven. Discovered tests and conftest.py also count as outside callers, including configured test roots inside the package. Test-quality exclusions do not exempt imports; project exclusions and normal suppressions apply. This does not change api/missing-facade-export's separate count_tests opt-in for API expansion.

## Bad

```python
# caller.py
from app.users.application.get_user import GetUser
from app.users.application.update_user import UpdateUser
from app.users.application.delete_user import DeleteUser
```

## Good

```python
# caller.py, after deliberate facade exports are defined
from app.users.application import DeleteUser, GetUser, UpdateUser
```

## How to fix

Consider exporting the caller's supported API from the package facade. Use proposed_exports to review missing re-exports. A cycle_check of cycle blocks bundling: keep the imports or resolve dependency direction first. No automatic rewrite is performed. If these independent dependencies are intentional, retain them or adjust the advisory threshold. Declare public: ['.'] to enforce facade-only imports.

## Config

- `architecture.packages`
- `architecture.import_graph.type_checking`
- `project.test_roots`

Explain it in the terminal with `smelt explain api/excess-package-import-paths`.
