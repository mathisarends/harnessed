# tests/missing-mock-spec

A mock stands in for an object without specifying its interface.

- **Category:** tests
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Specify the interface of mocks used as collaborators

## Why

An unrestricted mock can keep answering an attribute after it was removed from the real collaborator. This opt-in review follows recognized Mock, MagicMock, NonCallableMock, NonCallableMagicMock and AsyncMock constructions to direct reads or writes of collaborator attributes, also through fixtures that return or yield the mock, in the same file or a conftest.py; the finding stays on the construction. It also reports a SimpleNamespace that holds a mock or lambda, directly or in a nested namespace, when it is passed to a production constructor or function, directly or through a local name. Calls on the mock itself and its own control attributes are allowed. A positional spec, spec, spec_set or wraps satisfies the check. patch and mocker.patch without autospec stay out: the kind of object a string target names is unknown, and the patch rules already report those lines. The review leaves argument unpacking, autospec calls and mocks that helpers return to the reader. If the mock ban applies in the same check, it takes precedence.

## Bad

```python
gateway = AsyncMock()
gateway.fetch.return_value = response
```

## Good

```python
gateway = AsyncMock(spec=Gateway)
gateway.fetch.return_value = response
```

## How to fix

Pass the collaborator type as a spec or use create_autospec when the test also needs signature enforcement. Replace a SimpleNamespace stand-in with a fake of the collaborator's type or a specced mock.

## Config

- `rules`
- `tests.forbidden_mock_paths`
- `tests.quality_exclude`

Explain it in the terminal with `smelt explain tests/missing-mock-spec`.
