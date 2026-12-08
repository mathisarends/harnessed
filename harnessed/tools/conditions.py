from collections.abc import Callable

from harnessed.kernel import PluginScope, RegistrationState, Scope

from .binding import bind_reader, is_asynchronous

type ToolCondition = Callable[..., bool]


def validate_condition(condition: Callable[..., object] | None) -> None:
    """Reject values that cannot serve as a synchronous ``when=`` predicate."""
    if condition is None:
        return
    if not callable(condition):
        raise TypeError("Tool conditions must be a synchronous predicate returning a bool")
    if is_asynchronous(condition):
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
    validate_condition(condition)
    reader = bind_reader(condition, callback, owner, subject="Tool condition", expects="a bool")
    if not reader.ready(scope):
        return False
    result = reader.read(scope)
    if not isinstance(result, bool):
        raise TypeError("Tool conditions must return a bool")
    return result
