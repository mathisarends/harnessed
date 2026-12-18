# fastapi/missing-route-contract

A FastAPI route does not declare its operation_id, status_code or response_model.

- **Category:** fastapi
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** error
- **Automatic fix:** none; repair by hand
- **Guide:** Declare operation_id, status_code and response_model on every FastAPI route
- **Smell:** Generated clients depend on an operation ID, status or schema that no one wrote down.
- **No smell:** A route that is not part of the published API; set include_in_schema=False.
- **Fix:** Add the missing arguments with the values the route has today, then change them on purpose.

## Why

These three arguments are the part of the OpenAPI contract that generated clients depend on. FastAPI fills in what is missing: it builds the operation_id from the function name and path, uses status 200 and reads the response model from the return annotation. A refactoring of the function can then change the public API unnoticed. This opt-in convention asks for all three on the decorator, also when response_model repeats the return annotation: the decorator states the contract, the annotation serves the type checker. It reads the HTTP method decorators and api_route on an APIRouter from fastapi or fastapi_canon, or on a FastAPI application, that is assigned once in the module body. response_model=None counts as declared, while None for the other two leaves the default in place. With FastAPI Canon, response= declares the status and content, so only operation_id is needed beside it. Routes outside the schema (include_in_schema=False on the route or its router), decorators with a ** argument, add_api_route calls, websockets, routers imported from another module, router factories and tests are outside scope. The rule does not compare response_model with the return annotation and does not check that an operation_id is unique.

## Bad

```python
from fastapi import APIRouter

router = APIRouter(prefix="/tasks")

@router.post("")
async def create_task(request: CreateTaskRequest) -> TaskResponse:
    ...
```

## Good

```python
from fastapi import APIRouter, status

router = APIRouter(prefix="/tasks")

@router.post(
    "",
    operation_id="create_task",
    status_code=status.HTTP_201_CREATED,
    response_model=TaskResponse,
)
async def create_task(request: CreateTaskRequest) -> TaskResponse:
    ...

@router.delete(
    "/{task_id}",
    operation_id="delete_task",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
)
async def delete_task(task_id: TaskId) -> None:
    ...
```

## How to fix

Add the missing arguments to the decorator. To keep the API as it is, declare the status the route returns today, the model from the return annotation, and response_model=None where the route returns a Response or no body. A new operation_id renames the method in generated clients, so regenerate them, or declare the generated ID if it has to stay. No source is rewritten. Enable rules: {fastapi/missing-route-contract: error}.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain fastapi/missing-route-contract`.
