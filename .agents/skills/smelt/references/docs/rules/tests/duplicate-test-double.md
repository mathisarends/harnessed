# tests/duplicate-test-double

Several test modules in one member define doubles of the same project port.

- **Category:** tests
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Share compatible doubles of the same port across test modules

## Why

Each local implementation must be kept in step with the port. The review groups top-level classes in test_*.py and *_test.py that explicitly inherit the same project ABC or Protocol through a resolved import. It recognizes explicit ABC, ABCMeta and Protocol declarations. Shared support modules, structural implementations, function-local classes and mock specs do not count. The method sets can differ because the review looks for opportunities to share a contract; it cannot prove the doubles are interchangeable. Workspace members are considered independently.

## Bad

```python
# test_create.py
class CreateStore(Store): ...
# test_update.py
class UpdateStore(Store): ...
# test_delete.py
class DeleteStore(Store): ...
```

## Good

```python
# tests/support.py
class InMemoryStore(Store): ...
# tests import InMemoryStore and give it scenario data.
```

## How to fix

Share a compatible double in a support module or a conftest fixture. Keep scenario-specific behavior local when sharing would obscure the test.

## Config

- `rules`
- `rules.tests/duplicate-test-double.min_modules`
- `tests.quality_exclude`

Explain it in the terminal with `smelt explain tests/duplicate-test-double`.
