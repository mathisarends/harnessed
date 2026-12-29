# Development and CI

The package lives directly in `harnessed/`. Use one uv-managed `.venv`; alternate
Python versions use managed interpreters and isolated runs instead of permanent
`.venv-312` or `.venv-313` directories.

```bash
uv sync --locked --all-extras
uv run smelt policy check --active
uv run ruff check --no-fix --no-fix-only
uv run ruff format --check
uv run smelt check
uv run pylint harnessed examples scripts
uv run ty check --error-on-warning
uv run pytest
uv run prek run --all-files
uv build --no-sources
uv run python scripts/check_wheel.py
uv run twine check --strict dist/*
```

If `dist/` contains older builds, pass the wheel path explicitly to
`scripts/check_wheel.py`; its default requires exactly one wheel in that directory.

`uv.lock` pins development tools, including Smelt CLI 0.40.0, and optional
provider dependencies. Install the commit hooks with `uv run prek install`.
Existing pre-commit users should run `uv run prek install --force` once to
replace the installed Git hooks. The hook definitions stay in
`.pre-commit-config.yml`, which prek reads directly; Dependabot continues to
update the pinned hook revisions through its `pre-commit` ecosystem.

`smelt policy check --active` checks the shared settings in `.smelt/base.yml` and
that `smelt.yml` extends them. Ruff runs separately. It extends `.smelt/ruff.toml`,
which belongs to this project; `pyproject.toml` holds the additions and exceptions.

Ruff requires parameter and return annotations in the SDK, examples, scripts,
test support and typing contracts. Pytest modules (`test_*.py`) may infer
signatures. The check for explicit `Any` (`ANN401`) applies throughout.

Ruff enforces modern syntax. It also bounds function complexity (McCabe 12, at most 12 branches, 6 returns and
50 statements), simplifies expressions (`SIM`, `C4`, `RUF`, `PTH`) and guards
interfaces against unused parameters, positional boolean flags and access to
another object's private members (`ARG`, `FBT`, `SLF001`).

Split a function that exceeds a limit into named steps instead of raising the
limit; a necessary private access names its invariant on the line above its
`noqa`. Ty checks production code, examples, scripts and positive/negative
consumer contracts. Expected failures must remain real errors; unused ignore
comments are errors too.

Tests use topic groups without enforcing source mirroring. Pytest uses its
importlib mode so modules such as `core/test_compaction.py` and
`plugins/test_compaction.py` can share a basename without import collisions.

## CI coverage

| Check | Coverage |
| --- | --- |
| Quality | Smelt, Ruff, Pylint, ty and repository hooks run by prek |
| Runtime | Linux x Python 3.12, 3.13, 3.14 and 3.15; Windows x 3.12; macOS x 3.15 |
| Platform types | ty for Linux, Windows and macOS x every supported Python version, on one Linux host |
| Examples | Offline scripts executed by the test suite |
| Distribution | Build and install the wheel outside the checkout |

CI runs for pull requests and for pushes to `main`. A branch without a pull request
can be checked by running the **CI** workflow manually.

Actions and uv are pinned. CI workflow token permissions are read-only; CI runs on
the same ref replace obsolete runs. The release workflow grants OIDC access only
to its PyPI upload job and repository write access only to its release-asset job.
Provider tests use native SDK mocks, not credentials or live API calls. Optional
integrations have isolated missing-extra tests.

## Test layout

The test tree groups topics under `tests/kernel/`, `tests/core/` (including
runtime, prompt, session and tools), `tests/plugins/`, `tests/backends/`,
`tests/sandbox/`, `tests/openai_live/`, `tests/models/` and `tests/testing/`.
Application composition, architecture and executable-example checks stay at the
test root. Consumer typing contracts live in `tests/typing/`.
The `repository-contracts` hook runs the architecture and repository tests locally
and in CI. They check the known runtime cycle, plugin independence, public exports,
optional imports, SDK imports in examples and Python snippets, and the version
of the bundled Smelt skill.

Smelt checks strict architecture coverage, direct and transitive dependencies,
the owners of provider SDKs and YAML, startup without optional extras, kernel
facade imports, source conventions and test quality. Its full check runs
through prek and CI; the changed check is for the edit loop. See the
[Smelt policy and review guidance](smelt.md) for the configuration rationale,
reviewed exceptions and analysis limits.

## Maintain the docs

Write guides for the current SDK. Give each task one home in
`docs/guides/`, runtime contracts in `docs/concepts/` and API summaries in
`docs/reference/`. Link new guides from the [documentation index](../index.md).
Keep public documentation and examples in English. Check links and section
anchors when moving content. Keep version comparisons and migration steps
in the [changelog](../../CHANGELOG.md). Leave the README unchanged unless
the user explicitly requests an edit to it.

## Prepare a release

Review changes since the last published tag and check open issues and pull
requests. Choose a minor release for incompatible API or storage changes.
Verify that the version is available on GitHub and PyPI.

Set the version in `pyproject.toml` and run `uv lock` without upgrading
dependencies. Add one unreleased entry to the [changelog](../../CHANGELOG.md)
with the changes and any upgrade steps. Review the guides against the SDK
and update the [compatibility policy](../releases.md) only if it changes.
Run the checks above with all provider extras.

The build produces `dist/harnessed-<version>.tar.gz` and
`dist/harnessed-<version>-py3-none-any.whl`.
Use a clean `dist/` directory so the wheel smoke check selects exactly one version.

Release blockers include failing static checks or tests, broken documentation
links, missing upgrade instructions, inconsistent versions or an unverified
distribution. Require the full CI matrix on the final release source, including
the native Docker test on Linux. Local skips for unavailable optional sandbox
backends are expected; review their reasons instead of treating them as coverage.
The release dry run below verifies the matrix and distributions together before
publication.

Validate both artifacts and the rendered package description before uploading:

```bash
uv run --locked --no-sync twine check --strict dist/*
```

### Configure Trusted Publishing once

The release workflow uses GitHub's OIDC identity with PyPI. No PyPI API token or
GitHub secret is required. In the repository settings, the `pypi` environment must
allow deployment only from tags matching `v*`.

For the first release, add a pending GitHub publisher at
[PyPI account publishing](https://pypi.org/manage/account/publishing/):

| PyPI field | Value |
| --- | --- |
| PyPI project name | `harnessed` |
| Owner | `mathisarends` |
| Repository name | `harnessed` |
| Workflow name | `release.yml` |
| Environment name | `pypi` |

The workflow field is the filename, without `.github/workflows/`. If the project
already exists under your account, add the same publisher in the project's
Publishing settings instead. A pending publisher creates the project on its
first successful upload; see the
[PyPI setup guide](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/).

### Validate and publish a release

1. Merge the release preparation into `main`. Use a matching `v<version>` tag and
   ensure its commit contains `.github/workflows/release.yml`. For a draft whose
   tag does not exist yet, set its target to the final commit SHA. If a tag already
   exists, verify it points at that final commit before publishing.
2. In Actions, select **Release**, then **Run workflow** on `main` for a dry run.
   It runs the full CI matrix, builds both distributions, checks the installed
   wheel and validates metadata with Twine. Download `python-distributions` and
   `distribution-hashes` to inspect the artifacts. Manual runs never upload to
   PyPI or change a GitHub release.
3. Confirm the PyPI publisher is registered. Replace the unreleased label
   in the changelog with the publication date, merge that change and target
   the release at the final commit on `main`.
4. Publish the GitHub release. This triggers the release workflow, which requires
   the tagged commit to belong to `main` and its tag to match `pyproject.toml`.
   It reruns the full CI matrix and builds and verifies the distributions before
   uploading them through the `pypi` environment with Trusted Publishing and
   attestations. A branch push or a tag push alone does not publish a package.
5. Wait for the **Release** workflow to succeed. After PyPI accepts the upload,
   the workflow attaches the same wheel, source archive and `SHA256SUMS` to the
   GitHub release, replacing any provisional draft assets. Confirm the package
   is available on [PyPI](https://pypi.org/project/harnessed/).

If publication fails, inspect the failed job before retrying. An upload failure
before PyPI accepts any files can be retried after fixing the publisher setup.
PyPI files are immutable; do not rebuild or overwrite an already published
version.

For a partial upload, inspect which files PyPI accepted and recover using the
original verified workflow artifacts. Duplicate uploads fail explicitly. If only
attachment of GitHub assets failed after a successful PyPI upload, rerun failed
jobs so the workflow reuses the verified artifacts without republishing.
