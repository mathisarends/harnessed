# tests/forbidden-mock

A recognized mocking operation occurs in a test path that forbids mocks.

- **Category:** tests
- **Activation:** policy — Enabled when tests.forbidden_mock_paths contains test path patterns.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Use real objects or small fakes instead of mocks

## Why

Domain tests can exercise real domain objects and injected fakes. This opt-in path policy rejects recognized unittest.mock constructors/patching, standard pytest-mock operations and pytest.MonkeyPatch setattr/delattr replacements, including setup fixtures. MonkeyPatch receivers can be the standard fixture, annotated instances, constructors, aliases or context() scopes. MonkeyPatch setenv/delenv, mapping and directory setup are not counted as collaborator replacements. It does not infer arbitrary test doubles or traverse fixture dependencies.

## Bad

```python
from unittest.mock import Mock
def test_rule():
    service = Mock()
```

## Good

```python
def test_rule():
    result = calculate_total([10, 20])
    assert result == 30
```

## How to fix

Use real domain objects or a small fake implementing the port. Keep boundary mocking in explicitly permitted test paths; use a reasoned suppression for an intentional exception.

## Config

- `tests.forbidden_mock_paths`
- `tests.quality_exclude`

Explain it in the terminal with `smelt explain tests/forbidden-mock`.
