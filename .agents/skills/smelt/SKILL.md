---
name: smelt
description: Configure and enforce Python coding conventions with Smelt.
---

# Smelt

Use the project's pinned CLI and follow its `smelt.yml`.

Discover commands with `smelt --help` and rules with `smelt rules`.
Browse library checks with `smelt rules --integrations`.
Use `smelt explain <family>` to find the rule for a code smell.

When adopting or reviewing project conventions, run
`smelt rules --unconfigured --counts` and inspect `smelt rules --all`
for explicitly disabled rules. Review candidates with `smelt explain <rule>`
and try `smelt check --select <rule>` before enabling them.
`--select` respects explicit `off` settings.

Write code in the style of its neighbors, then run `smelt check --changed`
and fix the findings. Run `smelt check --staged` before committing and a full
`smelt check` after policy changes. If it is unclear which policy applies to
a file, run `smelt context <path> --verbose`.

For projects using Smelt Policy, run `smelt policy show` to inspect settings
and `smelt policy check --active` to check the shared base and its use.
Run `smelt policy sync` when adopting or updating the base.
Run the project's Ruff checks separately.

Never weaken checks or accept debt just to pass.
