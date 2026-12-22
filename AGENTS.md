# Repository guidance

- Edit `README.md` only on explicit request, including during formatting and releases.
- Follow [CONTRIBUTING.md](CONTRIBUTING.md) and the [SDK reference](docs/reference/sdk.md).
  Keep public signatures typed and stored messages backward compatible.
- Put enforceable rules in Smelt, Ruff or a regression test. Fix violations without
  weakening checks or recording debt.

## Workflow

1. Before editing Python, run `uv run smelt context <path> --guide`.
2. After editing, run `uv run smelt check --changed --base origin/main --fail-on warning`.
3. Run `uv run prek run --all-files`, `uv run ruff format --check .` and relevant
   `uv run pytest` tests. Review any automatic edits.

See [development and CI](docs/contributing/development.md) for setup and releases,
and [Smelt](docs/contributing/smelt.md) for hints, exceptions and upgrades.
