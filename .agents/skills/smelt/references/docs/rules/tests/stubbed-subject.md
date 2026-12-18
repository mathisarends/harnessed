# tests/stubbed-subject

A test replaces a method or a private collaborator of the production object it exercises.

- **Category:** tests
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** warning
- **Automatic fix:** none; repair by hand
- **Guide:** Inject collaborators instead of replacing parts of the object under test
- **Smell:** The test replaces part of the object it tests, so it checks its own stubs and breaks when the object is restructured.
- **No smell:** A deliberate seam test, such as forcing a rare failure path that no injected collaborator can reach; keep it with a reasoned suppression.
- **Fix:** Inject the replaced collaborator through the constructor and assert the observable result.

## Why

A test that stubs parts of the object it tests checks its own stubs, and it breaks when the object is restructured even if its behaviour stays the same. A replacement is an attribute assignment of a mock, lambda or test function, patch.object and mocker.patch.object, or monkeypatch.setattr and monkeypatch.delattr. Its receiver is a local name holding an instance of a project class, with the instance provenance of tests/private-access (constructors, __new__, annotations, fixtures and same-file helpers), or the project class itself. kind method replaces a method the class or its project bases define, public or private, including a private clock such as _now. kind private_collaborator replaces a chain whose first hop is a private attribute, such as pages._client.create_page, or a private field itself. The test must call another method on the same receiver afterwards, or on any instance of a replaced class; only constructing the class does not count, because the class may be an input to the code under test. Mock receivers, classes defined in tests and non-callable replacements such as a shorter timeout are not reported; a private collaborator may also be replaced by an instance of a test class. Spies are not reported either: a mock with wraps=, a side_effect that is the original, mocker.spy, and a function or lambda that calls the original it replaces observe the object rather than replace it. Public attributes that are not methods, attributes of unknown or runtime-decided classes, replacements in fixtures and helpers, unittest self attributes and module-level functions are not inferred.

## Bad

```python
async def test_create_page():
    pages = Pages(client=Client(token='t'))
    pages._client.create_page = AsyncMock(return_value=page)
    await pages.create(title='Plan')
    pages._client.create_page.assert_awaited_once_with(title='Plan')
```

## Good

```python
async def test_create_page():
    client = FakeClient()
    await Pages(client=client).create(title='Plan')
    assert client.pages == [Page(title='Plan')]
```

## How to fix

Inject the collaborator through the constructor, as a fake or a mock with a spec, and assert the observable result. A replaced method of the subject usually hides a collaborator, such as a clock or a transport: extract it and inject it.

## Config

- `rules`
- `tests.quality_exclude`

Explain it in the terminal with `smelt explain tests/stubbed-subject`.
