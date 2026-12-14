# typing/prefer-unquoted-annotations

An annotation is quoted where deferred evaluation makes quotes unnecessary.

- **Category:** typing
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** hint
- **Automatic fix:** some findings carry a fix
- **Guide:** Write annotations without quotes and rely on deferred evaluation
- **Smell:** An annotation is quoted although the module's annotations are deferred, or one future import would defer them.
- **No smell:** A package that forbids the future import before Python 3.14 keeps its quotes; set future_annotations: forbid for it. Strings in Literal and Annotated metadata are not reported.
- **Fix:** Remove the quotes; before Python 3.14 add from __future__ import annotations first and verify runtime annotation consumers.

## Why

Quoted annotations such as list["BrowserWorkspaceTab"] are invisible to rename refactorings, read differently from their neighbors and need a decision at every forward reference. One module-level from __future__ import annotations, or a declared Python 3.14+ minimum, defers every annotation instead. This opt-in style review reports one finding per module that quotes annotations of parameters, returns or annotated assignments: on 3.14+ targets or with the future import, the quotes are redundant; otherwise the module should add the future import. Strings inside Literal and Annotated metadata are values, not annotations, and are ignored, as are quoted names in runtime expressions such as cast() or TypeVar(bound=...). A package contract with future_annotations: forbid keeps quotes on targets before 3.14. Tests are not checked.

## Bad

```python
class BrowserHandoff(ABC):
    @abstractmethod
    async def tabs(self) -> list["BrowserWorkspaceTab"]: ...
```

## Good

```python
from __future__ import annotations

class BrowserHandoff(ABC):
    @abstractmethod
    async def tabs(self) -> list[BrowserWorkspaceTab]: ...
```

## How to fix

Remove the quotes; on targets before Python 3.14 add from __future__ import annotations first. The future import makes every annotation in the module a string at runtime, so verify runtime annotation consumers (dataclasses, Pydantic, FastAPI, dependency injection) and names imported only under TYPE_CHECKING. check --fix removes the quotes when the future import already defers the module's annotations; adding the import, and unquoting on 3.14+ targets where annotations are evaluated on access, needs --unsafe-fixes. Quoted text that is not a single-line expression is left for a manual edit. Enable rules: {typing/prefer-unquoted-annotations: hint}, or select typing/prefer-unquoted-annotations.

## Config

- `rules`
- `overrides`
- `project.python_version`

Explain it in the terminal with `smelt explain typing/prefer-unquoted-annotations`.
