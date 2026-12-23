import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import partial
from types import MethodType
from typing import Annotated, Any, NamedTuple, overload
from uuid import uuid4
from weakref import WeakKeyDictionary

from pydantic import BaseModel, ConfigDict, Field, RootModel, TypeAdapter, ValidationError
from pydantic.fields import FieldInfo

from harnessed.errors import (
    ApprovalUnavailable,
    ConfigError,
    DeclarationError,
    HarnessedError,
    ToolNameConflict,
)
from harnessed.kernel import (
    BindingPlan,
    Disposer,
    MountInfo,
    PluginBase,
    PluginScope,
    RegistrationState,
    Scope,
    ServiceKey,
    binding_plan,
    run_sync,
)
from harnessed.models import (
    ExecutionContext,
    ExternalExecution,
    JSONMapping,
    ModelRequest,
    ToolCall,
    ToolDefinition,
    ToolExecutionProvider,
    ToolKind,
    ToolResult,
    ToolStatus,
)

from .arguments import ToolArguments, tool_result_content
from .availability import (
    ToolAvailability,
    ToolDisabledReason,
    ToolExplanation,
    ToolInvocation,
    ToolOwnership,
    ToolRouting,
)
from .conditions import ToolCondition, evaluate_condition, validate_condition
from .context import ToolContext, ToolContexts
from .directory import ToolSearchPolicy, ToolSearchSource, tool_directory
from .envelope import (
    EnvelopeLayout,
    EnvelopePart,
    EnvelopePosition,
    EnvelopeSelector,
    InvalidEnvelope,
    envelope_models,
    envelope_selector,
)
from .execution import ToolExecutionBudget
from .freshness import validate_reviews
from .info import (
    ToolChain,
    ToolInfo,
    ToolMetadata,
    ToolPresentation,
)
from .offered import TEXT_RESULT, OfferedTool, result_schema
from .parameters import DisabledToolParameterError
from .policy import OutputLimit, OutputLimitSetting, validate_output_limit
from .references import ToolReference, ToolSelector, tool_reference, tool_selector
from .scheduling import (
    PreparedToolCall,
    ResourceSpec,
    ToolScheduling,
    resource_spec,
)

logger = logging.getLogger(__name__)

_UNSPECIFIED = object()
_TIMEOUT_ADAPTER = TypeAdapter(
    Annotated[float, Field(gt=0)] | None,
    config=ConfigDict(
        title="tool timeout", strict=True, allow_inf_nan=False, hide_input_in_errors=True
    ),
)


class ToolError(HarnessedError):
    pass


type ParameterFields = Callable[[Any], Mapping[str, FieldInfo]]
type ToolTimeout = float | Callable[[Any], float | None] | None


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str | None = None
    description: str = ""
    when: ToolCondition | None = None
    timeout_seconds: ToolTimeout = None
    parallel: bool = False
    resources: ResourceSpec = ()
    readonly: bool = False
    idempotent: bool = False
    action: StrEnum | None = None
    override: bool = False
    output_limit: OutputLimitSetting = OutputLimit.INHERIT
    parameter_fields: ParameterFields | None = None
    params: type[BaseModel] | None = None
    metadata: tuple[object, ...] = ()
    chain: ToolChain = ToolChain.CONTINUE
    presentation: ToolPresentation = ToolPresentation()
    envelope: tuple[type[BaseModel], ...] = ()
    deferred: bool | None = None
    kind: ToolKind = ToolKind.FUNCTION

    def __post_init__(self) -> None:
        self._require_declared_values()
        object.__setattr__(self, "metadata", ToolMetadata(self.metadata).values)
        object.__setattr__(self, "envelope", envelope_models(self.envelope))
        object.__setattr__(self, "chain", ToolChain(self.chain))
        object.__setattr__(self, "kind", ToolKind(self.kind))
        self._require_consistent_options()
        self._require_params()
        validate_output_limit(self.output_limit)
        validate_condition(self.when)

    def _require_declared_values(self) -> None:
        if self.action is not None and not isinstance(self.action, StrEnum):
            raise DeclarationError("action must be a StrEnum member")
        if not isinstance(self.presentation, ToolPresentation):
            raise DeclarationError("Tool presentation must be a ToolPresentation")

    def _require_consistent_options(self) -> None:
        if self.deferred and self.kind is ToolKind.TOOL_SEARCH:
            raise ConfigError("The tool search tool cannot itself be deferred")
        if self.parallel and self.chain is ToolChain.STOP_AFTER:
            raise ConfigError("STOP_AFTER tools must run sequentially")
        if not isinstance(self.description, str):
            raise DeclarationError("Tool description must be a string")

    def _require_params(self) -> None:
        if self.params is None:
            return
        if (
            not isinstance(self.params, type)
            or not issubclass(self.params, BaseModel)
            or self.params is BaseModel
            or issubclass(self.params, RootModel)
        ):
            raise DeclarationError("params must be a Pydantic BaseModel subclass, not RootModel")
        if self.parameter_fields is not None:
            raise ConfigError("params cannot be combined with parameter_fields; use model fields")

    @property
    def needs(self) -> tuple[type, ...]:
        return (ToolRegistry,)

    def mount(self, scope: Scope, callback: Callable) -> Disposer:
        return scope[ToolRegistry].mount_declared(self, callback, owner=scope)

    def registration_name(self, callback: Callable) -> str:
        return self.name or getattr(callback, "__name__", type(callback).__name__)


type ErrorFormatter = Callable[[ToolCall, Exception], str]


def format_tool_error(
    call: ToolCall, error: Exception, formatter: ErrorFormatter | None = None
) -> str:
    match error:
        case ToolError() | DisabledToolParameterError():
            logger.info("Tool %s rejected the call: %s", call.name, error)
        case TimeoutError():
            logger.warning("Tool %s timed out", call.name)
        case _:
            logger.error("Tool %s failed", call.name, exc_info=error)
    if formatter is not None:
        return formatter(call, error)
    match error:
        case ToolError() | DisabledToolParameterError():
            return str(error)
        case ValidationError():
            return f"ValidationError: Invalid arguments for {call.name}: " + str(error)
        case _:
            return f"{call.name} failed: {type(error).__name__}"


@dataclass(frozen=True, eq=False, slots=True)
class _RegistryEnvelope:
    model: type[BaseModel]
    select: EnvelopeSelector | None
    on_invalid: InvalidEnvelope
    position: EnvelopePosition
    registration: RegistrationState


class _CachedLayout(NamedTuple):
    envelopes: tuple[_RegistryEnvelope, ...]
    search: ToolSearchPolicy | None
    layout: EnvelopeLayout


@dataclass(frozen=True, eq=False, slots=True, weakref_slot=True)
class _RegisteredTool:
    definition: ToolDefinition
    callback: Callable
    owner_name: str
    registration: RegistrationState
    spec: ToolSpec
    timeout_seconds: float | None
    enabled: bool
    declared: EnvelopeLayout = field(kw_only=True)
    grant_key: str = field(default_factory=lambda: uuid4().hex, init=False)
    reachable: Callable[[], bool] | None = field(default=None, kw_only=True)

    @property
    def search_source(self) -> ToolSearchSource:
        name = self.owner_name if self.registration.mount_id is not None else "Other"
        if isinstance(self, _ExternalTool) and isinstance(self.execution, ExternalExecution):
            name = self.execution.server
        return ToolSearchSource.of(name, self.callback)

    def serves(self) -> bool:
        return self.enabled and (self.reachable is None or self.reachable())

    def unavailable(self, name: str) -> ToolResult | None:
        if not self.enabled:
            return ToolResult.unavailable(f"Tool {name} is disabled")
        if not self.serves():
            return ToolResult.unavailable(f"Tool {name} is unreachable")
        return None

    def approval_identity(self, execution: ExecutionContext | None) -> str:
        action = self.spec.action
        if action is None:
            return self.grant_key
        if (
            execution is None
            and isinstance(self.callback, MethodType)
            and isinstance(self.callback.__self__, ToolExecutionProvider)
        ):
            return self.grant_key
        return f"{type(action).__module__}:{type(action).__qualname__}:{action.value}"


@dataclass(frozen=True, eq=False, slots=True)
class _PythonTool(_RegisteredTool):
    plan: BindingPlan
    arguments: ToolArguments

    def execution_context(self, call: ToolCall) -> ExecutionContext | None:
        callback = self.callback
        if isinstance(callback, MethodType) and isinstance(
            callback.__self__, ToolExecutionProvider
        ):
            return callback.__self__.review_execution(self.spec.action, call.arguments)
        return None


type ExternalToolHandler = Callable[[Mapping[str, object], ToolContext], Awaitable[ToolResult]]


@dataclass(frozen=True, eq=False, slots=True)
class _ExternalTool(_RegisteredTool):
    handler: ExternalToolHandler
    execution: ExecutionContext | None = field(default=None, kw_only=True)
    returns: JSONMapping = field(default=TEXT_RESULT, kw_only=True)

    def execution_context(
        self,
        call: ToolCall,  # noqa: ARG002 -- shared with Python tools; the server is fixed
    ) -> ExecutionContext | None:
        return self.execution


type _Tool = _PythonTool | _ExternalTool


@dataclass(frozen=True, eq=False, slots=True)
class _Binding:
    tool: _Tool
    layout: EnvelopeLayout
    execution: ExecutionContext | None


@dataclass(frozen=True, eq=False, slots=True)
class _Converter:
    callback: Callable[[Any], ToolResult]
    registration: RegistrationState
    structured: bool


class ToolRegistry:
    def __init__(self, scope: Scope | PluginScope) -> None:
        self._ctx = scope
        self._tools: dict[str, list[_Tool]] = {}
        self._converters: dict[type, list[_Converter]] = {}
        self._references: list[ToolReference] = []
        self._envelopes: list[_RegistryEnvelope] = []
        self._layouts: WeakKeyDictionary[_RegisteredTool, _CachedLayout] = WeakKeyDictionary()
        self._returns: WeakKeyDictionary[_RegisteredTool, JSONMapping] = WeakKeyDictionary()

    def mount_declared(self, spec: ToolSpec, callback: Callable, *, owner: Scope) -> Disposer:
        fields = None
        if spec.parameter_fields is not None:
            if not isinstance(callback, MethodType):
                raise DeclarationError("parameter_fields requires a bound @tool method")
            fields = spec.parameter_fields(callback.__self__)
        return self.register(callback, spec=spec, owner=owner, parameter_fields=fields)

    def reference(self, selected: ToolReference, *, owner: Scope | PluginScope) -> None:
        def install(_registration: RegistrationState) -> Callable[[], None]:
            self._references.append(selected)
            return lambda: self._references.remove(selected)

        owner.register(install)

    def validate_references(self) -> None:
        for reference in self._references:
            if self._current_method(reference) is None:
                raise ConfigError(f"Referenced tool {reference.name!r} is not registered")

    def enable_search(
        self,
        *,
        eager: Sequence[ToolSelector] = (),
        owner: Scope | PluginScope | None = None,
    ) -> Disposer:
        owner = owner if owner is not None else Scope.current() or self._ctx
        return owner.provide(ToolSearchPolicy, ToolSearchPolicy(eager))

    def result_converter[T](
        self,
        kind: type[T],
        callback: Callable[[T], ToolResult],
        *,
        structured: bool = False,
        owner: Scope | PluginScope | None = None,
    ) -> Disposer:
        owner = owner if owner is not None else Scope.current() or self._ctx

        def install(registration: RegistrationState) -> Callable[[], None]:
            entries = self._converters.setdefault(kind, [])
            entry = _Converter(callback, registration, structured)
            entries.append(entry)
            self._returns.clear()

            def remove() -> None:
                entries.remove(entry)
                if not entries:
                    self._converters.pop(kind, None)
                self._returns.clear()

            return remove

        return owner.register(install)

    def envelope(
        self,
        model: type[BaseModel],
        *,
        select: EnvelopeSelector | None = None,
        on_invalid: InvalidEnvelope = InvalidEnvelope.DROP,
        position: EnvelopePosition = EnvelopePosition.LEADING,
        owner: Scope | PluginScope | None = None,
    ) -> Disposer:
        (model,) = envelope_models((model,))
        select = envelope_selector(select)
        on_invalid = InvalidEnvelope(on_invalid)
        position = EnvelopePosition(position)
        owner = owner if owner is not None else Scope.current() or self._ctx

        def install(registration: RegistrationState) -> Callable[[], None]:
            entry = _RegistryEnvelope(model, select, on_invalid, position, registration)
            envelopes = (*self._active_envelopes(), entry)
            for entries in self._tools.values():
                for tool in entries:
                    if isinstance(tool, _PythonTool):
                        _ = _layout_for(
                            tool.definition,
                            tool.spec,
                            tool.declared,
                            callback=tool.callback,
                            envelopes=envelopes,
                        )
            self._envelopes.append(entry)
            return lambda: self._envelopes.remove(entry)

        return owner.register(install)

    async def _call(
        self,
        tool: _Tool,
        call: ToolCall,
        *,
        scope: Scope | PluginScope,
        call_context: ToolContext | None,
        layout: EnvelopeLayout | None,
        default_timeout_seconds: float | None,
    ) -> ToolResult:
        with tool.registration.activate():
            async with ToolExecutionBudget(
                tool.timeout_seconds
                if tool.timeout_seconds is not None
                else default_timeout_seconds
            ):
                validate_reviews()
                if layout is None:
                    layout = self._layout(tool)
                _, own_arguments = layout.split(call.arguments)
                if isinstance(tool, _ExternalTool):
                    if call_context is None:
                        raise DeclarationError("External tools require a ToolContext")
                    return await tool.handler(own_arguments, call_context)
                arguments = tool.arguments.parse(own_arguments)
                extra: dict[ServiceKey[Any], object] = (
                    {ToolContext: call_context} if call_context is not None else {}
                )
                bound = tool.plan.bind(scope, kwargs=arguments, extra=extra)
                if inspect.iscoroutinefunction(tool.callback):
                    value = await tool.callback(*bound.args, **bound.kwargs)
                else:
                    value = await run_sync(
                        partial(tool.callback, *bound.args, **bound.kwargs),
                        on_cancel=call_context.signal.set if call_context is not None else None,
                    )
                    if inspect.isawaitable(value):
                        value = await value
        return self._result(value)

    def _layout(self, tool: _Tool) -> EnvelopeLayout:
        envelopes = self._active_envelopes()
        search = self._ctx.get(ToolSearchPolicy)
        cached = self._layouts.get(tool)
        if cached is not None and cached.search is search and cached.envelopes == envelopes:
            return cached.layout
        layout = _layout_for(
            tool.definition,
            tool.spec,
            tool.declared,
            callback=tool.callback,
            envelopes=envelopes,
            skip_conflicts=True,
        )
        if search is not None and tool.spec.deferred is not False:
            info = _tool_info(tool.spec, layout, callback=tool.callback)
            if search.defers(info):
                layout = replace(layout, definition=replace(layout.definition, deferred=True))
        self._layouts[tool] = _CachedLayout(envelopes, search, layout)
        return layout

    def _active_envelopes(self) -> tuple[_RegistryEnvelope, ...]:
        return tuple(entry for entry in self._envelopes if entry.registration.active)

    def _result(self, value: object) -> ToolResult:
        if isinstance(value, ToolResult):
            return value
        converter = self._converter(type(value))
        if converter is not None:
            return converter.callback(value)
        return ToolResult(tool_result_content(value))

    def _converts_to_text(self, kind: type) -> bool:
        converter = self._converter(kind)
        return converter is not None and not converter.structured

    def _converter(self, kind: type) -> _Converter | None:
        for base in kind.__mro__:
            for entry in reversed(self._converters.get(base, ())):
                if entry.registration.active:
                    return entry
        return None

    @overload
    def tool[F: Callable[..., Any]](self, fn: F, /) -> F: ...

    @overload
    def tool[F: Callable[..., Any]](
        self,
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
        owner: Scope | PluginScope | None = None,
        params: type[BaseModel] | None = None,
        metadata: tuple[object, ...] = (),
        chain: ToolChain = ToolChain.CONTINUE,
        envelope: tuple[type[BaseModel], ...] = (),
        deferred: bool | None = None,
    ) -> Callable[[F], F]: ...

    def tool(
        self,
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
        owner: Scope | PluginScope | None = None,
        params: type[BaseModel] | None = None,
        metadata: tuple[object, ...] = (),
        chain: ToolChain = ToolChain.CONTINUE,
        envelope: tuple[type[BaseModel], ...] = (),
        deferred: bool | None = None,
    ):
        def register[C: Callable[..., object]](callback: C) -> C:
            self.register(
                callback,
                name=name,
                description=description,
                presentation=presentation,
                when=when,
                timeout_seconds=timeout_seconds,
                parallel=parallel,
                resources=resources,
                readonly=readonly,
                idempotent=idempotent,
                action=action,
                output_limit=output_limit,
                override=override,
                owner=owner,
                params=params,
                metadata=metadata,
                chain=chain,
                envelope=envelope,
                deferred=deferred,
            )
            return callback

        return register(fn) if fn is not None else register

    def register(
        self,
        callback: Callable,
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
        owner: Scope | PluginScope | None = None,
        spec: ToolSpec | None = None,
        parameter_fields: Mapping[str, FieldInfo] | None = None,
        params: type[BaseModel] | None = None,
        metadata: tuple[object, ...] = (),
        chain: ToolChain = ToolChain.CONTINUE,
        envelope: tuple[type[BaseModel], ...] = (),
        deferred: bool | None = None,
    ) -> Disposer:
        spec = spec or ToolSpec(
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
            params=params,
            metadata=metadata,
            chain=chain,
            envelope=envelope,
            deferred=deferred,
        )
        parallel = spec.parallel
        resources, readonly, override = spec.resources, spec.readonly, spec.override
        owner = owner if owner is not None else Scope.current() or self._ctx
        ToolScheduling(parallel)
        resources = resource_spec(resources)
        timeout_seconds = _resolve_timeout_seconds(spec.timeout_seconds, callback)
        plan = binding_plan(callback)
        tool_name = spec.registration_name(callback)
        existing = self._tools.get(tool_name, ())
        if existing and not override:
            previous = existing[-1].owner_name
            raise ToolNameConflict(
                f"Tool {tool_name!r} is already registered by {previous}; "
                f"{owner.owner_name} must declare override=True"
            )
        arguments = ToolArguments.from_signature(
            tool_name,
            plan.signature,
            plan.hints,
            injected=plan.dependencies.keys(),
            parameter_fields=parameter_fields,
            params=spec.params,
        )

        def install(registration: RegistrationState) -> Callable[[], None]:
            effective = arguments.activate(callback, registration, scope=owner)
            definition = ToolDefinition(
                tool_name,
                spec.description,
                effective.schema,
                kind=spec.kind,
            )
            declared = EnvelopeLayout.build(
                definition, spec.envelope, reserved_names=effective.disabled
            )
            _ = _layout_for(
                definition,
                spec,
                declared,
                callback=callback,
                envelopes=self._active_envelopes(),
            )
            enabled = evaluate_condition(spec.when, callback, registration, scope=owner)
            entry = _PythonTool(
                definition,
                callback,
                owner.owner_name,
                registration,
                spec,
                timeout_seconds,
                enabled,
                plan,
                effective,
                declared=declared,
            )
            entries = self._tools.setdefault(definition.name, [])
            entries.append(entry)
            logger.debug("Registered tool %s with owner %s", tool_name, owner.owner_name)

            def remove() -> None:
                entries.remove(entry)
                if not entries:
                    del self._tools[definition.name]

            return remove

        return owner.register(install)

    def register_external(
        self,
        definition: ToolDefinition,
        handler: ExternalToolHandler,
        *,
        execution: ExecutionContext | None = None,
        owner: Scope | PluginScope,
        spec: ToolSpec | None = None,
        reachable: Callable[[], bool] | None = None,
        returns: JSONMapping | None = None,
    ) -> Disposer:
        spec = spec or ToolSpec()
        if spec.name is not None and spec.name != definition.name:
            raise ConfigError("External tool spec name must match its definition")
        if spec.parameter_fields is not None or spec.params is not None:
            raise ConfigError("External tools use their definition's parameter schema")
        timeout_seconds = _TIMEOUT_ADAPTER.validate_python(spec.timeout_seconds)
        spec = replace(spec, resources=resource_spec(spec.resources))
        if definition.deferred:
            definition = replace(definition, deferred=False)
        ToolScheduling(spec.parallel)
        existing = self._tools.get(definition.name, ())
        if existing and not spec.override:
            raise ToolNameConflict(f"Tool {definition.name!r} is already registered")
        declared = EnvelopeLayout.build(definition, spec.envelope)

        def install(registration: RegistrationState) -> Callable[[], None]:
            enabled = evaluate_condition(spec.when, handler, registration, scope=owner)
            entry = _ExternalTool(
                definition,
                handler,
                owner.owner_name,
                registration,
                spec,
                timeout_seconds,
                enabled,
                handler,
                declared=declared,
                reachable=reachable,
                execution=execution,
                returns=TEXT_RESULT if returns is None else returns,
            )
            entries = self._tools.setdefault(definition.name, [])
            entries.append(entry)

            def remove() -> None:
                entries.remove(entry)
                if not entries:
                    del self._tools[definition.name]

            return remove

        return owner.register(install)

    def is_readonly(self, name: str) -> bool:
        tool = self._visible(self._tools.get(name, []))
        return tool is not None and tool.spec.readonly

    def retries_safely(self, name: str) -> bool:
        tool = self._visible(self._tools.get(name, []))
        if tool is None:
            return False
        return _tool_info(tool.spec, self._layout(tool), callback=tool.callback).retryable

    def ownership(self, mounts: tuple[MountInfo, ...]) -> ToolOwnership:
        declared = {
            mount.mount_id: tuple(
                item.name for item in mount.registrations if issubclass(item.kind, ToolSpec)
            )
            for mount in mounts
        }
        registered = {
            name: tool.registration.mount_id
            for name, entries in self._tools.items()
            if (tool := self._visible(entries)) is not None
        }
        return ToolOwnership(declared, registered)

    def _current_method(self, reference: ToolReference) -> _Tool | None:
        for entries in self._tools.values():
            tool = self._visible(entries)
            if tool is not None and reference.matches(tool.callback):
                return tool
        return None

    def explain(
        self, name: str | Callable[..., object] | ToolReference, *, scope: Scope | PluginScope
    ) -> ToolExplanation:
        if isinstance(name, str):
            wire_name = name
            tool = self._visible(self._tools.get(name, []))
        else:
            selected = tool_reference(name)
            wire_name = selected.name
            tool = self._current_method(selected)
        if tool is None:
            return ToolExplanation(wire_name, ToolAvailability.NOT_REGISTERED)
        definition = self._layout(tool).definition
        mount_id = tool.registration.mount_id
        missing = self._missing_services(tool, scope)
        if missing:
            return ToolExplanation(
                definition.name,
                ToolAvailability.MISSING_SERVICES,
                definition,
                missing_services=missing,
                mount_id=mount_id,
            )
        if not tool.enabled:
            reason = ToolDisabledReason.CONDITION
        elif not tool.serves():
            reason = ToolDisabledReason.UNREACHABLE
        else:
            routing = scope.get(ToolRouting)
            invocation = ToolInvocation.DIRECT
            if routing is not None:
                info = _tool_info(tool.spec, self._layout(tool), callback=tool.callback)
                if not routing.direct(info):
                    invocation = ToolInvocation.SCRIPT
            return ToolExplanation(
                definition.name,
                ToolAvailability.AVAILABLE,
                definition,
                mount_id=mount_id,
                invocation=invocation,
            )
        return ToolExplanation(
            definition.name,
            ToolAvailability.DISABLED,
            definition,
            mount_id=mount_id,
            disabled_reason=reason,
        )

    def resolve(self, selector: ToolSelector, *, scope: Scope | PluginScope) -> ToolInfo | None:
        selected = tool_selector(selector)
        for entries in self._tools.values():
            tool = self._visible(entries)
            if tool is None or not self._offered(tool, scope):
                continue
            info = _tool_info(tool.spec, self._layout(tool), callback=tool.callback)
            if info.matches(selected):
                return info
        return None

    @property
    def definitions(self) -> tuple[ToolDefinition, ...]:
        return self.visible_definitions(self._ctx)

    @property
    def offered(self) -> tuple[OfferedTool, ...]:
        offered: list[OfferedTool] = []
        for entries in self._tools.values():
            tool = self._visible(entries)
            if tool is not None and self._offered(tool, self._ctx):
                info = _tool_info(tool.spec, self._layout(tool), callback=tool.callback)
                offered.append(OfferedTool(info, tool.search_source, self._result_schema(tool)))
        return tuple(offered)

    def _result_schema(self, tool: _Tool) -> JSONMapping:
        if isinstance(tool, _ExternalTool):
            return tool.returns
        schema = self._returns.get(tool)
        if schema is None:
            schema = result_schema(tool.plan.hints, is_text=self._converts_to_text)
            self._returns[tool] = schema
        return schema

    def _offered(self, tool: _Tool, scope: Scope | PluginScope) -> bool:
        return tool.serves() and self._available(tool, scope)

    def _unavailable(
        self, tool: _Tool, call: ToolCall, scope: Scope | PluginScope
    ) -> ToolResult | None:
        unavailable = tool.unavailable(call.name)
        if unavailable is not None:
            return unavailable
        if not self._available(tool, scope):
            return ToolResult.error(f"Tool {call.name} is unavailable: missing injected service")
        return None

    def _available(self, tool: _Tool, scope: Scope | PluginScope) -> bool:
        return not self._missing_services(tool, scope)

    def _missing_services(
        self, tool: _Tool, scope: Scope | PluginScope
    ) -> tuple[ServiceKey[Any], ...]:
        required: list[ServiceKey[Any]] = []
        missing: list[ServiceKey[Any]] = []
        if isinstance(tool, _ExternalTool):
            if ToolContexts not in scope:
                missing.append(ToolContext)
        else:
            required.extend(
                dependency.key
                for dependency in tool.plan.dependencies.values()
                if not dependency.optional
            )
        missing.extend(
            key
            for key in dict.fromkeys(required)
            if key not in scope and not (key is ToolContext and ToolContexts in scope)
        )
        return tuple(dict.fromkeys(missing))

    def visible_definitions(self, scope: Scope | PluginScope) -> tuple[ToolDefinition, ...]:
        definitions: list[ToolDefinition] = []
        for entries in self._tools.values():
            tool = self._visible(entries)
            if tool is not None and self._offered(tool, scope):
                definitions.append(self._layout(tool).definition)
        return tuple(definitions)

    def prepare_search(
        self, request: ModelRequest, *, scope: Scope | PluginScope, provides_hints: bool
    ) -> ModelRequest:
        policy = scope.get(ToolSearchPolicy)
        if policy is None:
            return request
        request = policy.prepare(request)
        search = request.tool_search
        if search is None or provides_hints:
            return request
        groups: dict[ToolSearchSource, list[ToolDefinition]] = {}
        for definition in request.tools:
            if not definition.deferred:
                continue
            tool = self._visible(self._tools.get(definition.name, []))
            if (
                tool is None
                or not self._offered(tool, scope)
                or not self._layout(tool).definition.deferred
            ):
                continue
            groups.setdefault(tool.search_source, []).append(definition)
        if not groups:
            return request
        enriched = replace(search, description=search.description + tool_directory(groups))
        tools = tuple(enriched if tool is search else tool for tool in request.tools)
        return replace(request, tools=tools)

    def _resolve(self, call: ToolCall, expected: object) -> _Tool | ToolResult:
        if call.malformed is not None:
            return ToolResult.error("Tool arguments must be a valid JSON object")
        tool = self._visible(self._tools.get(call.name, []))
        if expected is not _UNSPECIFIED and tool is not expected:
            return ToolResult.error(
                "Tool registration changed during batch planning; issue a fresh call"
            )
        if tool is None:
            return ToolResult.error(f"Unknown tool: {call.name}")
        return tool

    def _visible(self, entries: list[_Tool]) -> _Tool | None:
        return next((tool for tool in reversed(entries) if tool.registration.active), None)

    @staticmethod
    def needs_context(plan: PreparedToolCall) -> bool:
        binding = plan.binding
        return isinstance(binding, _Binding) and _needs_context(binding.tool)

    def check_enabled(self, plan: PreparedToolCall) -> ToolResult | None:
        tool = self._visible(self._tools.get(plan.call.name, []))
        bound = plan.binding.tool if isinstance(plan.binding, _Binding) else plan.binding
        if tool is not bound:
            return ToolResult.error(
                "Tool registration changed during batch planning; issue a fresh call"
            )
        if tool is None:
            return None
        return tool.unavailable(plan.call.name)

    def plan(self, call: ToolCall) -> PreparedToolCall:
        if call.malformed is not None:
            return PreparedToolCall(
                call,
                ToolScheduling(),
                ToolResult.error("Tool arguments must be a valid JSON object"),
            )
        tool = self._visible(self._tools.get(call.name, []))
        if tool is None:
            return PreparedToolCall(call, ToolScheduling())
        resources = tool.spec.resources
        keys = resources(call) if callable(resources) else resources
        if inspect.isawaitable(keys):
            if inspect.iscoroutine(keys):
                keys.close()
            raise DeclarationError(
                "Resource resolvers must return resource names, not an awaitable"
            )
        if isinstance(keys, str) or not isinstance(keys, Iterable):
            raise DeclarationError("Resource resolvers must return an iterable of resource names")
        try:
            scheduling = ToolScheduling(tool.spec.parallel, tuple(keys))
        except ValidationError as error:
            raise ConfigError("Resource resolvers must return non-empty resource names") from error
        layout = self._layout(tool)
        envelope, _ = layout.split(call.arguments)
        execution = tool.execution_context(call)
        return PreparedToolCall(
            call,
            scheduling,
            binding=_Binding(tool, layout, execution),
            execution=execution,
            output_limit=tool.spec.output_limit,
            tool=_tool_info(tool.spec, layout, callback=tool.callback),
            grant_key=tool.approval_identity(execution),
            envelope=envelope,
        )

    async def execute(
        self,
        call: ToolCall,
        *,
        scope: Scope | PluginScope | None = None,
        call_context: ToolContext | None = None,
        _expected: object = _UNSPECIFIED,
        error_formatter: ErrorFormatter | None = None,
        default_timeout_seconds: float | None = None,
    ) -> ToolResult:
        planned = _expected.layout if isinstance(_expected, _Binding) else None
        expected = _expected.tool if isinstance(_expected, _Binding) else _expected
        tool = self._resolve(call, expected)
        if isinstance(tool, ToolResult):
            return tool
        scope = scope or self._ctx
        try:
            if (
                isinstance(_expected, _Binding)
                and tool.execution_context(call) != _expected.execution
            ):
                raise ApprovalUnavailable("Tool execution target changed; request a fresh call")
            unavailable = self._unavailable(tool, call, scope)
            if unavailable is not None:
                return unavailable
            if call_context is None and _needs_context(tool):
                call_context = scope[ToolContexts].create(call)
            return await self._call(
                tool,
                call,
                scope=scope,
                call_context=call_context,
                layout=planned,
                default_timeout_seconds=default_timeout_seconds,
            )
        except asyncio.CancelledError:
            if call_context is not None:
                call_context.signal.set()
            raise
        except TimeoutError as exc:
            return ToolResult(format_tool_error(call, exc, error_formatter), ToolStatus.TIMEOUT)
        except ApprovalUnavailable as exc:
            return ToolResult.unavailable(str(exc))
        except Exception as exc:  # noqa: BLE001 -- A tool failure becomes its error result.
            return ToolResult.error(format_tool_error(call, exc, error_formatter))


def _needs_context(tool: _Tool) -> bool:
    return isinstance(tool, _ExternalTool) or (
        isinstance(tool, _PythonTool)
        and any(dependency.key is ToolContext for dependency in tool.plan.dependencies.values())
    )


def _layout_for(
    definition: ToolDefinition,
    spec: ToolSpec,
    declared: EnvelopeLayout,
    *,
    callback: Callable,
    envelopes: Iterable[_RegistryEnvelope],
    skip_conflicts: bool = False,
) -> EnvelopeLayout:
    info = _tool_info(spec, declared, callback=callback)
    shared = tuple(
        EnvelopePart(entry.model, entry.on_invalid, entry.position)
        for entry in envelopes
        if entry.select is None or entry.select(info)
    )
    return EnvelopeLayout.build(
        definition,
        spec.envelope,
        shared=shared,
        skip_conflicts=skip_conflicts,
        reserved_names=declared.reserved_names,
    )


def _tool_info(spec: ToolSpec, layout: EnvelopeLayout, *, callback: Callable) -> ToolInfo:
    return ToolInfo(
        layout.definition,
        ToolMetadata(spec.metadata),
        spec.readonly,
        spec.parallel,
        spec.chain,
        spec.presentation,
        idempotent=spec.idempotent,
        action=spec.action,
        envelope=tuple(binding.model for binding in layout.bindings),
        callback=callback,
    )


def _resolve_timeout_seconds(
    timeout_seconds: ToolTimeout, callback: Callable[..., object]
) -> float | None:
    if not callable(timeout_seconds):
        return _TIMEOUT_ADAPTER.validate_python(timeout_seconds)
    if (
        not isinstance(callback, MethodType)
        or not isinstance(callback.__self__, PluginBase)
        or not callback.__self__.is_active
    ):
        raise DeclarationError("Tool timeout_seconds resolvers require a mounted plugin method")
    if (
        inspect.iscoroutinefunction(timeout_seconds)
        or inspect.isgeneratorfunction(timeout_seconds)
        or inspect.isasyncgenfunction(timeout_seconds)
    ):
        raise DeclarationError("Tool timeout_seconds resolvers must be synchronous")
    resolved = timeout_seconds(callback.__self__)
    if inspect.isawaitable(resolved):
        if inspect.iscoroutine(resolved):
            resolved.close()
        raise DeclarationError("Tool timeout_seconds resolvers must return seconds or None")
    return _TIMEOUT_ADAPTER.validate_python(resolved)
