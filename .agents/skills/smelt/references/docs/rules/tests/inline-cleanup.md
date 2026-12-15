# tests/inline-cleanup

A test runs cleanup in the finally block of its own try statement.

- **Category:** tests
- **Activation:** policy — Enabled when rules.tests/inline-cleanup.repeated_cleanup selects review of repeated lifecycle code. Enable by rule setting or --select to check the built-in default.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Clean up test resources in a yield fixture or a context manager
- **Smell:** The test body carries resource cleanup that hides the scenario and repeats across tests.
- **No smell:** Keep cleanup that belongs to the scenario of this one test; suppress it with that reason.
- **Fix:** Move the setup and the cleanup into a yield fixture or a context manager.

## Why

A try/finally in a test body mixes resource lifecycle with the scenario and can repeat the same cleanup across tests. A yield fixture or a context manager states the lifecycle once. By default this opt-in hint reports each test function with a try statement whose finally block does something, once per test at the first such statement. A finally block with an assert statement in the test's own scope is part of the scenario, including when a branch encloses the assert. The check skips such blocks, blocks that only pass, and try statements inside nested functions or classes, fixtures and helper functions. Cleanup that depends on the scenario of one test can be the clearest form, so the finding is a review. Set rules.tests/inline-cleanup.repeated_cleanup to {} for one hint per module with at least three matching tests, or set min_tests there (minimum two). In this mode a test must end in try/finally without handlers. Its only cleanup statement must call the same no-argument cleanup method on a local result of the same constructor or factory. Awaited and synchronous calls count separately. Fixture values, reassignment, assertions in or after cleanup and compound cancellation sequences stay out. Name matching cannot establish equivalent lifecycles.

## Bad

```python
def test_upload(tmp_path):
    server = start_server(tmp_path)
    try:
        assert upload(server.url).ok
    finally:
        server.stop()
```

## Good

```python
@pytest.fixture
def server(tmp_path):
    running = start_server(tmp_path)
    yield running
    running.stop()

def test_upload(server):
    assert upload(server.url).ok
```

## How to fix

Move the setup and the cleanup into a yield fixture when several tests share the resource, or into a context manager such as contextlib.closing, ExitStack or the resource's own with support. Use monkeypatch to restore attributes and environment variables. Keep the block where the cleanup belongs to one scenario only, and suppress that finding with the reason.

## Config

- `rules`
- `tests.quality_exclude`
- `rules.tests/inline-cleanup.repeated_cleanup.min_tests`

Explain it in the terminal with `smelt explain tests/inline-cleanup`.
