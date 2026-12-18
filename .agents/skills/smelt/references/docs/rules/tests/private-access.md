# tests/private-access

A test imports or reads a private production name through a known module or instance.

- **Category:** tests
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Test public behavior; do not import or read private production names

## Why

Testing an observable public contract lets internal helpers change without rewriting tests. This opt-in convention checks imports, module-qualified accesses and direct instance reads/calls into analyzed production modules. Instance provenance comes from known production constructors (including analyzed facade re-exports), Cls.__new__(Cls) and object.__new__(Cls), explicit annotations, and fixture returns/yields with an annotation or consistent known constructor/alias shape. One call to an unambiguous, undecorated helper in the same test file is followed the same way: its return annotation, or one known instance shape every return statement shares. Fixed tuple fixtures and helper results preserve known component types when unpacked. A public attribute of a known instance is typed one hop deep, from its annotation on the class or from the only constructor call __init__ assigns to it (self.tabs = Tabs()), so instance.tabs._attach() is reported; the attributes of that attribute are not typed again. monkeypatch.setattr/delattr(obj, '_name', ...), patch.object(obj, '_name') and mocker.patch.object(obj, '_name') are reported as access 'patch' when obj is a production module, class or known instance; replacing a private UPPER_CASE constant with a literal, such as a shorter timeout, is not. Unknown factories, conflicting outputs, builtin getattr/setattr reflection, local fakes and dunder names are excluded. Instance assignments are excluded so intentional immutability probes remain valid. A deliberate public re-export remains public. No general type inference or fixture execution is performed.

## Bad

```python
from app.service import _normalize
def test_normalize():
    assert _normalize('A') == 'a'
```

## Good

```python
from app.service import normalize
def test_normalize():
    assert normalize('A') == 'a'
```

## How to fix

Exercise the supported behavior that uses the helper. A patched private collaborator, such as _connect or _create_client, is a seam: inject it through the constructor or a parameter and pass a fake. Keep a reasoned exception for a deliberate implementation/protocol test; do not expose internals solely to silence a warning. In multiline imports, place the exception on the affected imported name so formatting preserves its scope.

## Config

- `rules`
- `tests.quality_exclude`

Explain it in the terminal with `smelt explain tests/private-access`.
