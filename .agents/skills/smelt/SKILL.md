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

Write code in the style of its neighbors, then run `smelt check --changed`
and fix the findings. Run `smelt check --staged` before committing and a full
`smelt check` after policy changes. If it is unclear which policy applies to
a file, run `smelt context <path> --verbose`.

When the project also uses Ruff, run `smelt verify` for the full check.
Use `smelt policy show` to inspect shared settings and `smelt policy check`
to check copies. Run `smelt policy sync` when adopting or updating them.

Never weaken checks or accept debt just to pass.
