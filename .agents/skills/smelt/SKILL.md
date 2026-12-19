---
name: smelt
description: Use Smelt to inspect a Python project's conventions, check edits and staged changes, and configure smelt.yml, hooks or CI.
---

# Use Smelt

Read the project's instructions and use its pinned CLI. In a uv project, run
`uv run smelt` for the commands below. Compare `smelt --version` with the
installed skill's `VERSION`. If they differ, consult the project's CLI and
matching documentation. `smelt skill install --force` replaces the installed
copy, including local edits.

## Edit Python code

1. Before creating or moving code, run `smelt context <module-or-path>`.
   Planned Python paths work too. Check the owning package and layer.
2. Run `smelt context <path> --guide` for the conventions that apply to the
   target and its tests. Keep package exceptions local. Use
   `smelt config show --sources` to trace inherited settings.
3. After editing, run `smelt check --changed --fail-on warning --format concise`.
   This compares with HEAD. Add `--base origin/main` for a branch review,
   substituting the actual base. Run the relevant tests and project checks.
4. Before committing, run `smelt check --staged --fail-on warning`. This reads
   the Git index, including partially staged files and policy. Review and
   stage any hook fixes before checking again.

## Resolve findings

Use `smelt explain <rule-name>` for examples, inference limits and repairs.
Inspect evidence with `smelt check --format text`. Review hints in context.
Preserve public contracts and behavior. Preview fixes with `smelt check --diff`
and review any unsafe changes separately.

Fix the cause. Never weaken checks, broaden exclusions or accept debt just
to pass. For a justified exception, name the specific rule and reason.

## Change policy

Read the project's `smelt.yml` or `smelt.yaml`. To evaluate a rule, run
`smelt check --select <rule-name>`. A declared policy activates its check.
Run a full `smelt check --fail-on warning` after policy changes and in CI.
In a workspace, run it from the root to include all members.

## Offline reference

Read only the guide relevant to the task.

- [Setup](references/README.md), [CLI](references/docs/cli.md) and [hooks and CI](references/docs/integrations.md)
- [Configuration and workspaces](references/docs/configuration.md), [rule selection](references/docs/rule-selection.md) and [rule catalog](references/docs/rules/README.md)
- [Architecture](references/docs/architecture.md), [source conventions](references/docs/structure.md) and [tests](references/docs/testing.md)
- [Debt and exceptions](references/docs/adoption.md), [upgrades](references/docs/upgrading.md) and [changelog](references/CHANGELOG.md)
