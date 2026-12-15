# frameworks/fastapi-canon-contract-in-router

A FastAPI Canon router defines a wire model or HTTP error.

- **Category:** frameworks
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** warning
- **Automatic fix:** none; repair by hand
- **Guide:** Keep FastAPI Canon models and public errors outside router modules

## Why

A router should compose its transport contract from imported definitions. In modules assigning a FastAPI Canon APIRouter at module scope, check locally defined Pydantic wire models and direct Error assignments. Aliases are recognized. Imported contracts, router factories and plain FastAPI routers are outside scope.

## Bad

```python
from fastapi_canon import APIRouter, Error
from pydantic import BaseModel

router = APIRouter()
class Query(BaseModel):
    text: str
MISSING = Error(KeyError, status=404, code='missing')
```

## Good

```python
from fastapi_canon import APIRouter
from .schemas import Query
from .errors import MISSING

router = APIRouter(raises=[MISSING])
```

## How to fix

Move wire models to schemas.py and HTTP error values to errors.py, then import those definitions into the router.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain frameworks/fastapi-canon-contract-in-router`.
