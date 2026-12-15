# meta/unused-allowance

No observed cross-feature dependency uses a default-deny allowance.

- **Category:** meta
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Keep cross-feature allowances tied to observed or documented planned dependencies
- **Smell:** A permission survived the last use of a dependency.
- **No smell:** Keep a planned integration with a comment explaining why the permission is reserved.
- **Fix:** Review the permission with its owner before changing it.

## Why

A long list can be necessary. Review each allowance against distinct importer and target pairs under the configured type-only and transitive policies. A full check with complete coverage can identify an unused entry. Partial checks, omitted members, exclusions and unresolved relevant loads cannot establish absence. Overlapping matches stay visible in the detailed coverage report and never trigger removal advice. Static analysis cannot observe every runtime dependency or future use.

## Bad

```python
allow: ['domain -> application']  # no matching edge
```

## Good

```python
allow: []  # after confirming the permission is obsolete
```

## How to fix

Review the usage report with the policy owner. Keep and document intended future access. Remove only obsolete permissions and rerun the full check.

## Config

- `architecture.cross_feature.allow`
- `architecture.import_graph.transitive`
- `architecture.import_graph.type_checking`

Explain it in the terminal with `smelt explain meta/unused-allowance`.
