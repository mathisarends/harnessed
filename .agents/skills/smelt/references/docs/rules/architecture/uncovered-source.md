# architecture/uncovered-source

Strict coverage found source outside the architecture policy or an exclusion without a reason.

- **Category:** architecture
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Keep new source inside the architecture policy, or exclude it with a reason

## Why

A passing architecture check is only useful when production code cannot silently escape its package selection or classification. Strict coverage inventories source roots and Python workspace members independently of project.root_packages. Pure package facades do not need their own layer.

## Bad

```yaml
# smelt.yml
project:
  root_packages: [backend]
rules:
  architecture/uncovered-source: error
# A new workspace library exists but is not selected or classified.
```

## Good

```yaml
# smelt.yml
project:
  root_packages: [backend, client]
  source_roots: [backend/src, libs/client/src]
rules:
  architecture/uncovered-source: error
architecture:
  layers:
    infrastructure: {modules: [client]}
```

## How to fix

Select missing production packages and assign their architecture role. Move unclassified implementation into an existing layer. Deliberately excluded code needs project.exclude entries with path and reason. Coverage gaps cannot be hidden by debt, inline ignores or a narrowed check.

## Config

- `project.root_packages`
- `project.source_roots`
- `project.exclude`
- `architecture.layers.<layer>.modules`

Explain it in the terminal with `smelt explain architecture/uncovered-source`.
