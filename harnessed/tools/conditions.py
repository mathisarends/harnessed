import inspect
from collections.abc import Callable
from types import MethodType

from harnessed.kernel import BindingPlan, PluginScope, RegistrationState, Scope, binding_plan

from .context import ToolContext

type ToolCondition = Callable[..., bool]


def validate_condition(condition: Callable[..., object] | None) -> None:
    """Reject values that cannot serve as a synchronous ``when=`` predicate."""
    if condition is None:
        return
    if not callable(condition):
        raise TypeError("Tool conditions must be a synchronous predicate returning a bool")
    if (
        inspect.iscoroutinefunction(condition)
        or inspect.isgeneratorfunction(condition)
        or inspect.isasyncgenfunction(condition)
    ):
        raise TypeError("Tool conditions must be synchronous and return a bool")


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
    predicate, plan = _predicate_plan(condition, callback)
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
        raise TypeError("Tool conditions must be synchronous and return a bool")
    if not isinstance(result, bool):
        raise TypeError("Tool conditions must return a bool")
    return result


def _predicate_plan(
    condition: ToolCondition, callback: Callable[..., object]
) -> tuple[Callable[..., object], BindingPlan]:
    validate_condition(condition)
    predicate: Callable[..., object] = condition
    parameters = tuple(inspect.signature(predicate).parameters.values())
    if (
        inspect.isfunction(predicate)
        and parameters
        and parameters[0].name == "self"
        and isinstance(callback, MethodType)
    ):
        predicate = MethodType(predicate, callback.__self__)
    if not inspect.isroutine(predicate):
        predicate = predicate.__call__
    validate_condition(predicate)
    plan = binding_plan(predicate)
    if any(name not in plan.dependencies for name in plan.signature.parameters):
        raise TypeError("Tool condition parameters must use Inject")
    if any(dependency.key is ToolContext for dependency in plan.dependencies.values()):
        raise TypeError("Tool conditions cannot depend on per-call ToolContext")
    return predicate, plan
