# tests/parameter-dependent-branch

A parametrized test checks an outcome only in a branch on its parameter.

- **Category:** tests
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Keep one scenario per parametrized test and pass expectations as parameters
- **Smell:** Cases that run different checks hide behind one test name.
- **No smell:** Keep a branch whose cases share a real scenario and differ in one optional detail; suppress it with that reason.
- **Fix:** Pass the differing expectation as a parameter, or split the test by scenario.

## Why

Parametrization promises one scenario with different data. A branch on the parameter turns the test into several scenarios that share one body, so a reader cannot see which checks belong to which case and a check in the branch does not run for the others. This opt-in hint reports a test when an if statement or a match on names from a direct pytest.mark.parametrize decorator encloses a recognized outcome check. The condition may read attributes and items of a parameter, but no other name. Conditional expressions, branches that only prepare input, rebound parameters, indirect parameters, parametrized fixtures and class or module level marks are outside the check.

## Bad

```python
@pytest.mark.parametrize('kind', ['file', 'directory'])
def test_delete(kind):
    request = delete(kind)
    assert request.method == 'DELETE'
    if kind == 'directory':
        assert request.params['recursive'] == 'true'
```

## Good

```python
@pytest.mark.parametrize(
    ('kind', 'params'),
    [('file', {}), ('directory', {'recursive': 'true'})],
)
def test_delete(kind, params):
    request = delete(kind)
    assert request.method == 'DELETE'
    assert request.params == params
```

## How to fix

Pass the differing expectation as a parameter so every case runs the same checks, or write one test per scenario when setup or assertions differ.

## Config

- `rules`
- `tests.quality_exclude`
- `tests.assertion_helpers`

Explain it in the terminal with `smelt explain tests/parameter-dependent-branch`.
