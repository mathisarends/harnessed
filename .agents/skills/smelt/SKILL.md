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
- After policy changes, run `smelt check`.

Fix findings without weakening rules or accepting debt.
