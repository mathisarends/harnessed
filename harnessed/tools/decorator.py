import inspect
from collections.abc import Callable
from enum import StrEnum
from functools import wraps
from typing import Any, overload

from pydantic import BaseModel

from harnessed.errors import LifecycleError
from harnessed.kernel import PluginBase, registration

from .conditions import ToolCondition
from .info import ToolChain, ToolPresentation
from .policy import OutputLimit, OutputLimitSetting
from .registry import ParameterFields, ToolSpec, ToolTimeout
from .scheduling import ResourceSpec, resource_spec


@overload
def tool[F: Callable[..., Any]](fn: F, /) -> F: ...


@overload
def tool[F: Callable[..., Any]](
    *,
    name: str | None = None,
    description: str = "",
    presentation: ToolPresentation | None = None,
    when: ToolCondition | None = None,
    timeout_seconds: ToolTimeout = None,
    parallel: bool = False,
    resources: ResourceSpec = (),
    readonly: bool = False,
    idempotent: bool = False,
    action: StrEnum | None = None,
    output_limit: OutputLimitSetting = OutputLimit.INHERIT,
    override: bool = False,
    parameter_fields: ParameterFields | None = None,
    params: type[BaseModel] | None = None,
    metadata: tuple[object, ...] = (),
    chain: ToolChain = ToolChain.CONTINUE,
    envelope: tuple[type[BaseModel], ...] = (),
    deferred: bool | None = None,
) -> Callable[[F], F]: ...


def tool(
    fn=None,
    /,
    *,
    name: str | None = None,
    description: str = "",
    presentation: ToolPresentation | None = None,
    when: ToolCondition | None = None,
    timeout_seconds: ToolTimeout = None,
    parallel: bool = False,
    resources: ResourceSpec = (),
    readonly: bool = False,
    idempotent: bool = False,
    action: StrEnum | None = None,
    output_limit: OutputLimitSetting = OutputLimit.INHERIT,
    override: bool = False,
    parameter_fields: ParameterFields | None = None,
    params: type[BaseModel] | None = None,
    metadata: tuple[object, ...] = (),
    chain: ToolChain = ToolChain.CONTINUE,
    envelope: tuple[type[BaseModel], ...] = (),
    deferred: bool | None = None,
):
    resources = resource_spec(resources)
    spec = ToolSpec(
        name=name,
        description=description,
        presentation=presentation if presentation is not None else ToolPresentation(),
        when=when,
        timeout_seconds=timeout_seconds,
        parallel=parallel,
        resources=resources,
        readonly=readonly,
        idempotent=idempotent,
        action=action,
        override=override,
        output_limit=output_limit,
        parameter_fields=parameter_fields,
        params=params,
        metadata=metadata,
        chain=chain,
        envelope=envelope,
        deferred=deferred,
    )
    decorate = declare_tool(spec)
    return decorate(fn) if fn is not None else decorate


def declare_tool[F: Callable[..., Any]](spec: ToolSpec) -> Callable[[F], F]:
    def decorate(callback: F) -> F:
        vars(callback)["_harnessed_tool"] = spec
        return registration(spec)(callback)

    return decorate


def activation_tool(callback: Callable[..., Any]) -> Callable[..., Any]:
    parameters = tuple(inspect.signature(callback).parameters)

    def check_recipe(args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        if args:
            owner = args[0]
        elif parameters:
            owner = kwargs.get(parameters[0])
        else:
            owner = None
        if isinstance(owner, PluginBase) and not owner.is_active:
            raise LifecycleError(
                "Tools can be called only on an active plugin instance, not its recipe "
                "or a disposed activation"
            )

    if inspect.iscoroutinefunction(callback):

        @wraps(callback)
        async def asynchronous(*args: object, **kwargs: object) -> object:
            check_recipe(args, kwargs)
            return await callback(*args, **kwargs)

        return asynchronous

    @wraps(callback)
    def synchronous(*args: object, **kwargs: object) -> object:
        check_recipe(args, kwargs)
        return callback(*args, **kwargs)

    return synchronous
