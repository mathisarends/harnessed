import inspect
from collections.abc import Callable
from dataclasses import dataclass
from types import MethodType
from typing import Any

from harnessed.kernel import (
    BindingPlan,
    PluginScope,
    RegistrationState,
    Scope,
    ServiceKey,
    binding_plan,
)

from .context import ToolContext


@dataclass(frozen=True)
class StateReader:
    """A synchronous callable bound to a tool's mount that resolves its services per read."""

    call: Callable[..., object]
    plan: BindingPlan
    owner: Scope | RegistrationState
    contract: str

    @property
    def required_services(self) -> tuple[ServiceKey[Any], ...]:
        keys = [
            dependency.key
            for dependency in self.plan.dependencies.values()
            if not dependency.optional
        ]
        return tuple(dict.fromkeys(keys))

    def ready(self, scope: Scope | PluginScope) -> bool:
        """Whether every required service of the callable is present in the scope."""
        return all(key in scope for key in self.required_services)

    def read(self, scope: Scope | PluginScope) -> object:
        bound = self.plan.bind(scope)
        with self.owner.activate():
            result = self.call(*bound.args, **bound.kwargs)
        if inspect.isawaitable(result):
            if inspect.iscoroutine(result):
                result.close()
            raise TypeError(self.contract)
        return result


def is_asynchronous(candidate: Callable[..., object]) -> bool:
    return (
        inspect.iscoroutinefunction(candidate)
        or inspect.isgeneratorfunction(candidate)
        or inspect.isasyncgenfunction(candidate)
    )


def bind_reader(
    reader: Callable[..., object],
    callback: Callable[..., object],
    owner: Scope | RegistrationState,
    *,
    subject: str,
    expects: str,
) -> StateReader:
    """Bind a plugin's unbound method to the tool's plugin and plan its injected services.

    `subject` names the callable in error messages, such as "Tool enabled predicate",
    and `expects` names what it returns.
    """
    parameters = tuple(inspect.signature(reader).parameters.values())
    if (
        inspect.isfunction(reader)
        and parameters
        and parameters[0].name == "self"
        and isinstance(callback, MethodType)
    ):
        reader = MethodType(reader, callback.__self__)
    if not inspect.isroutine(reader):
        reader = reader.__call__
    contract = f"{subject}s must be synchronous and return {expects}"
    if is_asynchronous(reader):
        raise TypeError(contract)
    plan = binding_plan(reader)
    if any(name not in plan.dependencies for name in plan.signature.parameters):
        raise TypeError(f"{subject} parameters must use Inject")
    if any(dependency.key is ToolContext for dependency in plan.dependencies.values()):
        raise TypeError(f"{subject}s cannot depend on per-call ToolContext")
    return StateReader(reader, plan, owner, contract)
