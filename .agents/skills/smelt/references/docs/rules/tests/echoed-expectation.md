# tests/echoed-expectation

Every outcome check in a test compares a result with a value the test configured itself.

- **Category:** tests
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** warning
- **Automatic fix:** none; repair by hand
- **Guide:** Assert behaviour that transforms the input, not the values the test configured
- **Smell:** The test only proves that a configured value is passed through, so it stays green when the behaviour breaks.
- **No smell:** Identity can be the contract, as for a cache or registry that must return the stored object; keep such a test with a reasoned suppression.
- **Fix:** Delete the test, or assert behaviour that transforms its input.

## Why

A test that expects exactly what it configured stays green when the behaviour breaks; only broken wiring turns it red. Two forms are recognized. kind mock_return compares a result with <mock>.return_value, or with the same name or literal the test configured as a return value: an assignment to return_value, or return_value= in a recognized Mock, AsyncMock, MagicMock, create_autospec or patch call, including decorators and pytest-mock. kind constructor_argument reads back a keyword argument from a project class the test constructed, x = Cls(k=v) followed by assert x.k == v, when nothing between the two uses x. Only == and is comparisons, unittest assertEqual and assertIs count. A test is reported only when every recognized outcome check is such an echo or a mock interaction assertion; one independent check keeps it. None, booleans, zero and empty literals are too common to count as echoes, and values that differ, such as normalised or derived ones, are never echoes. A callable configured with several values lets the test check which one the subject picks, so none of them counts; neither does the return value of a replaced clock, such as now, time or monotonic, which the subject stamps. Tests named for acceptance, with accept, allow, valid, permit or tolerate in the name, are positive validation tests: constructing the object is their check, so their constructor arguments are not echoes. Defaults copied from the source, positional constructor arguments, fixtures and helpers that configure return values are not inferred.

## Bad

```python
async def test_create_page():
    client = AsyncMock(spec=Client)
    client.create_page.return_value = page
    result = await Pages(client).create(title='Plan')
    assert result is page
```

## Good

```python
async def test_create_page():
    client = FakeClient()
    await Pages(client).create(title='Plan')
    assert client.pages == [Page(title='Plan', slug='plan')]
```

## How to fix

Delete the test if a public test already covers the behaviour. Otherwise assert behaviour that transforms the input, such as a derived value, a state change at the boundary or a raised error.

## Config

- `rules`
- `tests.assertion_helpers`
- `tests.quality_exclude`

Explain it in the terminal with `smelt explain tests/echoed-expectation`.
