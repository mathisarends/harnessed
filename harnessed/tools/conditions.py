import inspect
from collections.abc import Callable
from types import MethodType

from harnessed.kernel import BindingPlan, PluginScope, RegistrationState, Scope, binding_plan

from .context import ToolContext

type ToolCondition = Callable[..., bool]

_SYNCHRONOUS = "Tool conditions must be synchronous and return a bool"


def validate_condition(condition: Callable[..., object] | None) -> None:
    """Reject values that cannot serve as a synchronous ``when=`` predicate."""
    if condition is None:
        return
    if not callable(condition):
        raise TypeError("Tool conditions must be a synchronous predicate returning a bool")
    if _is_asynchronous(condition):
        raise TypeError(_SYNCHRONOUS)


def evaluate_condition(
    condition: ToolCondition | None,
    callback: Callable[..., object],
    owner: RegistrationState,
    *,
    scope: Scope | PluginScope,
) -> bool:
    """Evaluate a condition once for the registration that ``owner`` activates.

    An unbound method whose first parameter is ``self`` binds to the plugin
    instance of a bound ``callback``. A required injection missing from
    ``scope`` makes the condition false instead of failing the activation.
    """
    if condition is None:
        return True
    validate_condition(condition)
    predicate = _bound_predicate(condition, callback)
    plan = _injection_plan(predicate)
    if any(
        not dependency.optional and dependency.key not in scope
        for dependency in plan.dependencies.values()
    ):
        return False
    bound = plan.bind(scope)
    with owner.activate():
        result = predicate(*bound.args, **bound.kwargs)
    if inspect.isawaitable(result):
        if inspect.iscoroutine(result):
            result.close()
        raise TypeError(_SYNCHRONOUS)
    if not isinstance(result, bool):
        raise TypeError("Tool conditions must return a bool")
    return result


def _bound_predicate(
    condition: Callable[..., object], callback: Callable[..., object]
) -> Callable[..., object]:
    """Bind a plugin's unbound method to the tool's plugin; call a callable object directly."""
    parameters = tuple(inspect.signature(condition).parameters.values())
    if (
        inspect.isfunction(condition)
        and parameters
        and parameters[0].name == "self"
        and isinstance(callback, MethodType)
    ):
        return MethodType(condition, callback.__self__)
    if not inspect.isroutine(condition):
        return condition.__call__
    return condition


def _injection_plan(predicate: Callable[..., object]) -> BindingPlan:
    """Plan the predicate's injected services; every parameter must be injected."""
    if _is_asynchronous(predicate):
        raise TypeError(_SYNCHRONOUS)
    plan = binding_plan(predicate)
    if any(name not in plan.dependencies for name in plan.signature.parameters):
        raise TypeError("Tool condition parameters must use Inject")
    if any(dependency.key is ToolContext for dependency in plan.dependencies.values()):
        raise TypeError("Tool conditions cannot depend on per-call ToolContext")
    return plan


def _is_asynchronous(candidate: Callable[..., object]) -> bool:
    return (
        inspect.iscoroutinefunction(candidate)
        or inspect.isgeneratorfunction(candidate)
        or inspect.isasyncgenfunction(candidate)
    )
