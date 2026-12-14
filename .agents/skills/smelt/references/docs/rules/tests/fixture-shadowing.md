# tests/fixture-shadowing

A module-level test fixture shadows an ancestor conftest fixture.

- **Category:** tests
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Give local fixture variants a distinct registered name

## Why

Tests requesting the same fixture name in different modules can run with different setup. This opt-in hint compares module-level pytest and pytest-asyncio fixtures to the nearest ancestor conftest.py that declares the same registered name. Literal name= aliases are honored. A local fixture that asks for the previous fixture by name is an intentional extension. Nested conftest overrides are also allowed. Dynamic aliases, fixtures registered by plugins, and class-local fixtures are outside the check.

## Bad

```python
import pytest

# conftest.py already declares engine.
@pytest.fixture
def engine():
    return production_engine()
```

## Good

```python
import pytest

@pytest.fixture
def production_engine_fixture():
    return production_engine()
```

## How to fix

Give a distinct fixture variant its own registered name, then request it explicitly from the tests that use it.

## Config

- `rules`
- `tests.quality_exclude`

Explain it in the terminal with `smelt explain tests/fixture-shadowing`.
