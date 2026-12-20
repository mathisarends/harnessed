---
name: smelt
description: Configure and enforce Python coding conventions with Smelt.
---

# Smelt

Use the project's pinned CLI and follow its `smelt.yml`.

Discover commands with `smelt --help` and rules with `smelt rules`.
Browse library checks with `smelt rules --integrations` and the complete catalog with `smelt rules --all`.
Use `smelt explain <family>` to find the rule for a code smell.
Try `smelt check --select <rule>` before enabling it.

Run `smelt context <path>...` before writing or moving code. Add `--guide`
for all rules or `--verbose` for architecture and findings.
Run `smelt check --changed` after edits, `smelt check --staged` before
committing and a full `smelt check` after policy changes.

Never weaken checks or accept debt just to pass.
