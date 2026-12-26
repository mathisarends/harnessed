from __future__ import annotations

import json
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Protocol, cast

from pydantic import TypeAdapter

from harnessed.errors import OutputUnavailable
from harnessed.events import OutputValidatedEvent
from harnessed.models import to_dict
from harnessed.output.contracts import OutputTypes

if TYPE_CHECKING:
    from harnessed.models import UserMessage
    from harnessed.output.result import RunResult

    from .contracts import ChildLimits, ChildRuntime


class _RunHandle(Protocol):
    @property
    def id(self) -> str: ...

    async def result(self) -> RunResult[Any]: ...


class _StructuredChild(Protocol):
    async def submit(
        self, content: UserMessage, *, output: type, max_steps: int, token_budget: int | None
    ) -> _RunHandle: ...


async def submit_child(
    child: ChildRuntime, message: UserMessage, limits: ChildLimits, *, answer: ChildAnswer | None
) -> _RunHandle:
    if answer is None or answer.output is None:
        return await child.submit(
            message, max_steps=limits.max_steps, token_budget=limits.token_budget
        )
    return await cast(_StructuredChild, child).submit(
        message,
        output=answer.output,
        max_steps=limits.max_steps,
        token_budget=limits.token_budget,
    )


class ChildAnswer:
    def __init__(self, output: type | None) -> None:
        self.output = output
        self.identity = "text"
        self._adapter = None
        if output is None:
            return
        definition = OutputTypes().register(output).definition
        schema = json.dumps(to_dict(definition), sort_keys=True).encode()
        self.identity = f"json:{sha256(schema).hexdigest()}"
        self._adapter = TypeAdapter(output)
        self._schema_id = definition.id

    def __call__(self, result: RunResult[Any]) -> str:
        if self._adapter is None:
            if not result.text.strip():
                raise OutputUnavailable("The child returned no answer")
            return result.text
        value = result.require_output()
        if not any(
            isinstance(event, OutputValidatedEvent) and event.schema_id == self._schema_id
            for event in result.events
        ):
            raise OutputUnavailable("The child did not validate the requested output")
        data = self._adapter.dump_python(value, mode="json", warnings="error")
        return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
