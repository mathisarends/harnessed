# fastapi/redundant-router-name

A module's only FastAPI router has a name other than router.

- **Category:** fastapi
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Assign a module's only FastAPI router to the name router
- **Smell:** The only APIRouter of a module is named after its feature or module instead of router.
- **No smell:** A published name that code outside the project imports; keep it with a reasoned suppression.
- **Fix:** Rename the router to the suggested name and update imports and exports; where several routers meet, import their modules instead of adding aliases.

## Why

The module path already says which router a module holds, so release_router in features/release/presentation/router.py repeats it at every decorator and import. This opt-in convention settles on router. It reports an APIRouter from fastapi or fastapi_canon that is assigned in the module body, is the only one there and decorates an endpoint of the module. The name is not compared with the path, so a name that adds information is reported as well and belongs in the file name. Leading underscores are preserved. Modules with several routers, routers that only include other routers, modules that already use the name router for something else, router factories and tests are outside scope. Aliases at the import are not reported, because two modules named router can only be told apart that way.

## Bad

```python
# features/release/presentation/router.py
from fastapi import APIRouter

release_router = APIRouter(tags=["worker"])

@release_router.post("/release")
async def release_worker() -> None:
    ...
```

## Good

```python
# features/release/presentation/router.py
from fastapi import APIRouter

router = APIRouter(tags=["worker"])

@router.post("/release")
async def release_worker() -> None:
    ...

# a module that needs several routers
from app.presentation.routers import changes, files

ROUTERS = (changes.router, files.router)
```

## How to fix

Rename the router and update references, imports and exports. Where one module needs several routers, keep one router per module, such as routers/changes.py and routers/files.py, import these modules and use changes.router and files.router instead of aliases. If the old name says more than the module path, move that to the file name. Importing the router directly from its module avoids a re-export named router in a package initializer, which would hide a submodule of the same name. No automatic rename is performed. Enable rules: {fastapi/redundant-router-name: error}.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain fastapi/redundant-router-name`.
