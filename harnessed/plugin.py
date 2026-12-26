from __future__ import annotations

import inspect
from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from copy import copy
from dataclasses import replace
from types import get_original_bases
from typing import (
    Annotated,
    Any,
    ClassVar,
    Protocol,
    Self,
    TypeVar,
    cast,
    get_args,
    get_origin,
    overload,
    runtime_checkable,
)

from pydantic import BaseModel, ConfigDict, Field
from pydantic.dataclasses import dataclass as validated

from .errors import DeclarationError
from .events import RecordedEvent, TransientEvent
from .kernel import (
    Key,
    PluginBase as KernelPlugin,
    PluginScope,
    PluginSpec,
    Scope,
    as_plugin_spec,
    binding_plan,
)
from .models import VALUE_CONFIG, Model, NonEmptyText
from .prompts.values import InstructionContent, PromptContribution
from .skills import SkillContribution, SkillRegistry, SkillSource
from .tools import (
    ToolRegistry,
    ToolSpec,
    activation_tool,
)
from .workspace import Directory


@runtime_checkable
class MCPServerContribution(Protocol):
    async def register_mcp_tools(self, scope: PluginScope, registry: ToolRegistry) -> None:
        """Connect one server and register its tools and cleanup with this activation."""
        ...


@validated(frozen=True, config=VALUE_CONFIG, slots=True)
class Executable:
    name: Annotated[str, Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.+-]*$", max_length=128)]
    install: NonEmptyText | None = None


class ExecutableInstaller(Protocol):
    """Makes the executables of a plugin available in the workspace of one session."""

    async def prepare(
        self, executables: Sequence[Executable], *, replacing: Sequence[Executable] = ()
    ) -> tuple[str, ...]:
        """Return the names that were installed; raise if one is missing afterwards.

        An install line that differs from the one another active plugin claimed is a
        conflict, unless it is listed in replacing.
        """
        ...

    def claim(self, executables: Sequence[Executable], *, owner: PluginScope) -> None:
        """Hold the install lines of a prepared plugin until its owner closes."""
        ...


class PluginConfig(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        validate_default=True,
        allow_inf_nan=False,
        hide_input_in_errors=True,
    )


class Plugin[ConfigT: BaseModel](KernelPlugin):
    config: ConfigT
    emits: ClassVar[tuple[type[RecordedEvent | TransientEvent], ...]] = ()
    tool_search_description: ClassVar[str | None] = None
    _configuration_type: ClassVar[type[BaseModel] | None] = None

    @overload
    def __init__(
        self: Plugin[PluginConfig],
        *,
        config: None = None,
        name: str | None = None,
    ) -> None: ...

    @overload
    def __init__(
        self,
        *,
        config: ConfigT,
        name: str | None = None,
    ) -> None: ...

    def __init__(
        self,
        *,
        config: ConfigT | None = None,
        name: str | None = None,
    ) -> None:
        super().__init__(name=name)
        self.config = self._validated_config(config)

    def __init_subclass__(cls, **kwargs: Any) -> None:  # noqa: ANN401 -- Forward cooperative class keywords.
        super().__init_subclass__(**kwargs)
        if "Config" in vars(cls):
            raise DeclarationError(
                "Config aliases were removed; declare Plugin[YourConfig] instead"
            )
        if cls.tool_search_description is not None and not isinstance(
            cls.tool_search_description, str
        ):
            raise DeclarationError("tool_search_description must be a string or None")
        cls._configuration_type = cls._configuration_schema()
        cls._collect_emitted_events()
        providers = ("instructions", "skills", "mcp_servers", "executables", "workspace")
        for provider in providers:
            if provider in vars(cls) and not _synchronous(vars(cls)[provider]):
                raise DeclarationError(f"{provider}() must be a synchronous content provider")
        for name, member in tuple(vars(cls).items()):
            if callable(member) and isinstance(getattr(member, "_harnessed_tool", None), ToolSpec):
                if name in providers:
                    raise DeclarationError(f"{name}() is reserved for plugin contributions")
                setattr(cls, name, activation_tool(member))

    def __setattr__(self, name: str, value: object) -> None:
        if name == "config" and "config" in vars(self):
            raise AttributeError("Plugin configuration cannot be replaced after construction")
        super().__setattr__(name, value)

    def create_instance(self) -> Self:
        if "config" not in vars(self):
            raise DeclarationError("Plugin constructors must call super().__init__()")
        instance: Self = super().create_instance()
        object.__setattr__(instance, "config", self.config)
        return instance

    def instructions(self) -> InstructionContent:
        return ()

    def prompt_contribution(self) -> PromptContribution:
        name = as_plugin_spec(self).name
        provider = self.instructions if type(self).instructions is not Plugin.instructions else None
        return PromptContribution(name, provider)

    def skills(self) -> Sequence[SkillSource]:
        return ()

    def skill_contribution(self) -> SkillContribution | None:
        if type(self).skills is Plugin.skills:
            return None
        name = as_plugin_spec(self).name
        return SkillContribution(self, name, tuple(self.skills()))

    def executables(self) -> Sequence[Executable]:
        return ()

    def workspace(self) -> Directory:
        return Directory()

    def mcp_servers(self) -> Sequence[MCPServerContribution]:
        return ()

    async def setup(self, scope: PluginScope) -> None:
        pass

    async def teardown(self, scope: PluginScope) -> None:
        pass

    def _validated_config(self, config: ConfigT | None) -> ConfigT:
        schema = self._configuration_type
        if config is None:
            if schema is not None and schema is not PluginConfig:
                raise DeclarationError(
                    f"{type(self).__name__} requires config={schema.__name__}(...)"
                )
            config = cast(ConfigT, PluginConfig())
        if not isinstance(config, BaseModel):
            raise DeclarationError("config must be a frozen Pydantic model instance")
        if schema is not None and not isinstance(config, schema):
            raise DeclarationError(
                f"{type(self).__name__} requires a {schema.__name__} config instance"
            )
        if not config.model_config.get("frozen"):
            raise DeclarationError("Plugin Config models must be frozen; inherit PluginConfig")
        return config

    @classmethod
    def _collect_emitted_events(cls) -> None:
        bases = [base for base in cls.__bases__ if issubclass(base, Plugin)]
        if "emits" not in vars(cls) and not any(base.emits for base in bases):
            return
        declared = cls.emits if "emits" in vars(cls) else ()
        if not isinstance(declared, tuple):
            raise DeclarationError(f"{cls.__name__}.emits must be a tuple of event classes")
        for kind in declared:
            if not isinstance(kind, type) or not issubclass(kind, RecordedEvent | TransientEvent):
                raise DeclarationError(
                    f"{cls.__name__}.emits requires RecordedEvent or TransientEvent classes"
                )
        kinds: dict[type[RecordedEvent | TransientEvent], None] = {}
        for base in bases:
            kinds.update(dict.fromkeys(base.emits))
        kinds.update(dict.fromkeys(declared))
        cls.emits = tuple(kinds)

    def _configured_copy(self) -> Self:
        if self.recipe is not self:
            raise DeclarationError("Configure the plugin recipe before mounting it")
        configured: Self = copy(self)
        if (
            configured is self
            or type(configured) is not type(self)
            or configured.recipe is not configured
        ):
            raise DeclarationError(
                "Copying a plugin recipe must return a fresh recipe of the same class"
            )
        return configured

    @classmethod
    def _configuration_schema(cls) -> type[BaseModel] | None:
        models = tuple(dict.fromkeys(Plugin._configuration_models(cls, {})))
        if not models:
            return None
        selected = next(
            (model for model in models if all(issubclass(model, other) for other in models)), None
        )
        if selected is None:
            raise DeclarationError("Plugin bases declare incompatible configuration models")
        return selected

    @staticmethod
    def _configuration_models(
        base: object, substitutions: dict[TypeVar, object]
    ) -> list[type[BaseModel]]:
        origin = get_origin(base) or base
        if not isinstance(origin, type) or not issubclass(origin, KernelPlugin):
            return []
        arguments = get_args(base)
        if origin is Plugin:
            if not arguments:
                return []
            model = Plugin._resolve_type_argument(arguments[0], substitutions)
            if model is BaseModel:
                return []
            if not isinstance(model, type) or not issubclass(model, BaseModel):
                raise DeclarationError("Plugin[...] requires a Pydantic configuration model")
            return [model]
        bindings = dict(substitutions)
        parameters = vars(origin).get("__parameters__", ())
        for parameter, argument in zip(parameters, arguments, strict=bool(arguments)):
            bindings[parameter] = Plugin._resolve_type_argument(argument, substitutions)
        models: list[type[BaseModel]] = []
        for parent in get_original_bases(origin):
            models.extend(Plugin._configuration_models(parent, bindings))
        return models

    @staticmethod
    def _resolve_type_argument(value: object, substitutions: dict[TypeVar, object]) -> object:
        while isinstance(value, TypeVar) and value in substitutions:
            replacement = substitutions[value]
            if replacement is value:
                break
            value = replacement
        if isinstance(value, TypeVar):
            return value.__bound__
        return value

    def _as_plugin_spec(self) -> PluginSpec:
        for name, callback in (("setup", self.setup), ("teardown", self.teardown)):
            plan = binding_plan(callback)
            if plan.dependencies:
                raise DeclarationError(
                    f"{type(self).__name__}.{name}() cannot use Inject parameters; "
                    "declare plugin service fields with needs(T) or observes(T)"
                )
            parameters = tuple(plan.signature.parameters.values())
            if (
                not inspect.iscoroutinefunction(callback)
                or len(parameters) != 1
                or parameters[0].kind
                not in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            ):
                raise DeclarationError(
                    f"{type(self).__name__}.{name}() must be async and accept "
                    "one scope: PluginScope parameter"
                )
        spec = super()._as_plugin_spec()
        if type(self).mcp_servers is not Plugin.mcp_servers:
            spec = replace(spec, needs=(*spec.needs, ToolRegistry))
        if type(self).executables is not Plugin.executables:
            spec = replace(spec, needs=(*spec.needs, ExecutableInstaller))
        return spec

    async def _setup(self, scope: Scope) -> None:
        if type(self).executables is not Plugin.executables:
            executables = self.executables()
            installer = scope[ExecutableInstaller]
            await installer.prepare(executables)
            installer.claim(executables, owner=scope.plugin_scope)
        await self.setup(scope.plugin_scope)
        registry = scope.get(SkillRegistry)
        if registry is not None and type(self).skills is not Plugin.skills:
            await registry.activate(self.recipe, owner=scope)
        for server in self.mcp_servers():
            if not isinstance(server, MCPServerContribution):
                raise DeclarationError("mcp_servers() must return MCP server recipes")
            await server.register_mcp_tools(scope.plugin_scope, scope[ToolRegistry])

    async def _teardown(self, scope: Scope) -> None:
        await self.teardown(scope.plugin_scope)


class Service[T](Plugin):
    def __init__(self, key: type[T] | Key[T], value: T) -> None:
        super().__init__()
        self.key = key
        self.value = value
        self.slot = "model" if key is Model else None

    async def setup(self, scope: PluginScope) -> None:
        if self.key is Model and isinstance(self.value, AbstractAsyncContextManager):
            await scope.enter(self.value)
        scope.provide(self.key, self.value)

    def _as_plugin_spec(self) -> PluginSpec:
        spec = super()._as_plugin_spec()
        provides = tuple(dict.fromkeys((*spec.provides, self.key)))
        return replace(spec, provides=provides)


def _synchronous(provider: object) -> bool:
    return (
        callable(provider)
        and not inspect.iscoroutinefunction(provider)
        and not inspect.isasyncgenfunction(provider)
    )
