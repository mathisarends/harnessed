# Repository guidance

- Edit `README.md` only on explicit request, including during formatting and releases.
- Follow [CONTRIBUTING.md](CONTRIBUTING.md) and the [SDK reference](docs/reference/sdk.md).
  Keep public signatures typed and stored messages backward compatible.
- Put enforceable rules in Smelt, Ruff or a regression test. Fix violations without
  weakening checks or recording debt.

## Workflow

1. Write Python in the style of its neighbors.
2. After editing, run `uv run smelt check --changed --base origin/main` and fix the findings.
3. Run `uv run prek run --all-files`, which includes the full Smelt and Ruff
   checks, and relevant `uv run pytest` tests. Review any automatic edits.

See [development and CI](docs/contributing/development.md) for setup and releases,
and [Smelt](docs/contributing/smelt.md) for exceptions and upgrades.
