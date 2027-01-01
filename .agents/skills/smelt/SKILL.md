---
name: smelt
description: Check Python project conventions with Smelt.
---

# Smelt

Use the project's pinned Smelt and follow its `smelt.yml`.

- Before adding or moving code, or when unsure, run `smelt context <path>`.
- After edits, run `smelt check --changed` against HEAD.
- For unclear findings, run `smelt explain <rule>`.
- Before committing, run `smelt check --staged`.
- Use `smelt style show` or `smelt architecture show` to inspect one domain.
- Keep overrides in the project. `smelt style sync` replaces the optional
  `.smelt/style.yml` copy. The project owns `.smelt/architecture.yml`.
- After configuration changes, run `smelt check --strict-coverage`.

Fix findings without weakening rules or accepting debt.
