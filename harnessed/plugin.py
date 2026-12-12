from __future__ import annotations

import inspect
from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from copy import copy
from dataclasses import replace
from types import get_original_bases
from typing import (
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

from pydantic import BaseModel, ConfigDict

from harnessed.events import DurableEvent, TransientEvent
from harnessed.kernel import (
    Key,
    PluginScope,
    PluginSpec,
    Scope,
    as_plugin_spec,
    binding_plan,
)
from harnessed.kernel import PluginBase as KernelPlugin
from harnessed.models import Model
from harnessed.prompts.values import InstructionContent, PromptContribution
from harnessed.skills import SkillContribution, SkillRegistry, SkillSource
from harnessed.tools import (
    ToolRegistry,
    ToolSpec,
    activation_tool,
)


@runtime_checkable
class MCPServerContribution(Protocol):
    async def register_mcp_tools(self, scope: PluginScope, registry: ToolRegistry) -> None:
        """Connect one server and register its tools and cleanup with this activation."""
        ...


class InstallableSpec(Protocol):
    """The package identity contributed by a plugin."""

    @property
    def manager(self) -> str:
        """Name the package manager used to resolve this package."""
        ...

    @property
    def name(self) -> str:
        """Name the package within this manager."""
        ...

    @property
    def version(self) -> str | None:
        """Return the exact release, or None to accept any installed release."""
        ...


class InstallableRegistry(Protocol):
    async def register(
        self, items: Sequence[InstallableSpec], *, owner: PluginScope, plugin: type[Plugin]
    ) -> None:
        """Apply the installation policy before the contributor's setup can run."""
        ...


class PluginConfig(BaseModel):
    """Default external configuration policy; plugin schemas may extend it."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        validate_default=True,
        allow_inf_nan=False,
        hide_input_in_errors=True,
    )


class Plugin[ConfigT: BaseModel](KernelPlugin):
    """A configured recipe reconstructed for each activation.

    Declare lifetime service bindings with needs()/observes() and mutable runtime data
    with PluginState. Constructors describe capabilities; setup acquires resources
    and registers cleanup on its PluginScope. Agent composition collects instructions.

    List session event classes in ``emits``. The plugin exposes each original class
    by name for pattern matching and hooks, even before a session opens.
    """

    config: ConfigT
    emits: ClassVar[tuple[type[DurableEvent | TransientEvent], ...]] = ()
    events: tuple[type[DurableEvent | TransientEvent], ...] = ()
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
        schema = self._configuration_type
        if config is None:
            if schema is not None and schema is not PluginConfig:
                raise TypeError(f"{type(self).__name__} requires config={schema.__name__}(...)")
            # The no-config overload and runtime schema check select the empty model.
            config = cast(ConfigT, PluginConfig())
        if not isinstance(config, BaseModel):
            raise TypeError("config must be a frozen Pydantic model instance")
        if schema is not None and not isinstance(config, schema):
            raise TypeError(f"{type(self).__name__} requires a {schema.__name__} config instance")
        if not config.model_config.get("frozen"):
            raise TypeError("Plugin Config models must be frozen; inherit PluginConfig")
        self.config = config

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if "Config" in vars(cls):
            raise TypeError("Config aliases were removed; declare Plugin[YourConfig] instead")
        cls._configuration_type = cls._configuration_schema()
        cls._bind_emitted_events()
        providers = ("instructions", "skills", "mcp_servers", "installables")
        for provider in providers:
            if provider in vars(cls) and not _synchronous(vars(cls)[provider]):
                raise TypeError(f"{provider}() must be a synchronous content provider")
        for name, member in tuple(vars(cls).items()):
            if callable(member) and isinstance(getattr(member, "_harnessed_tool", None), ToolSpec):
                if name in providers:
                    raise TypeError(f"{name}() is reserved for plugin contributions")
                setattr(cls, name, activation_tool(member))

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "config" and "config" in vars(self):
            raise AttributeError("Plugin configuration cannot be replaced after construction")
        super().__setattr__(name, value)

    def create_instance(self) -> Self:
        """Reconstruct runtime attributes while retaining the validated frozen configuration."""
        if "config" not in vars(self):
            raise TypeError("Plugin constructors must call super().__init__()")
        instance: Self = super().create_instance()
        object.__setattr__(instance, "config", self.config)
        return instance

    def instructions(self) -> InstructionContent:
        """Return pure configuration-derived content, collected once per selected recipe.

        Mark subclass implementations with ``@override`` from ``typing``.

        Return text or an Instructions value for one section, or a tuple for
        several sections. Instructions can carry a title, file, or session factory.
        """
        return ()

    def prompt_contribution(self) -> PromptContribution:
        """Normalize this recipe's prompt metadata for the runtime."""
        name = as_plugin_spec(self).name
        provider = self.instructions if type(self).instructions is not Plugin.instructions else None
        return PromptContribution(name, provider)

    def skills(self) -> Sequence[SkillSource]:
        """Return the skills that teach the model to use this plugin.

        Mark subclass implementations with ``@override`` from ``typing``.

        Only names and descriptions enter the system prompt; the model loads a
        skill's instructions when a task needs them. Derive the sources from
        configuration alone. ``Skill.scan(files(__package__) / "skills")`` from
        ``importlib.resources`` finds the skill folders shipped in the plugin's
        package; filesystem paths must be absolute. Folders are read when a
        session opens.
        """
        return ()

    def skill_contribution(self) -> SkillContribution | None:
        """Normalize the skill sources declared by a plugin's ``skills()`` method."""
        if type(self).skills is Plugin.skills:
            return None
        name = as_plugin_spec(self).name
        return SkillContribution(self, name, tuple(self.skills()))

    def installables(self) -> Sequence[InstallableSpec]:
        """Declare sandbox packages from configuration for the lifetime of this activation.

        Mark subclass implementations with ``@override`` from ``typing``. The application's
        installation policy decides when to prepare them.
        """
        return ()

    def mcp_servers(self) -> Sequence[MCPServerContribution]:
        """Declare MCP server recipes from configuration. Each activation owns its connections.

        Mark subclass implementations with ``@override`` from ``typing``.
        """
        return ()

    async def setup(self, scope: PluginScope) -> None:
        """Acquire resources and publish services for this activation.

        Dependencies and PluginState are bound first. Publications become visible
        to other plugins after setup and declared registrations succeed. Failure
        or cancellation rolls back owned resources and registrations.
        """

    async def teardown(self, scope: PluginScope) -> None:
        """Finish a successful activation before its owned cleanup runs.

        Dependents stop first. State and dependencies remain bound through cleanup.
        This method is skipped when setup fails; register partial-acquisition
        cleanup immediately with scope.enter(), effect() or register().
        """

    @classmethod
    def _bind_emitted_events(cls) -> None:
        bases = [base for base in cls.__bases__ if issubclass(base, Plugin)]
        if "emits" not in vars(cls) and not any(base.emits for base in bases):
            return
        if "events" in vars(cls) or any(not base.emits and base.events for base in bases):
            raise TypeError(f"{cls.__name__} cannot declare both emits and events")
        declared = cls.emits if "emits" in vars(cls) else ()
        if not isinstance(declared, tuple):
            raise TypeError(f"{cls.__name__}.emits must be a tuple of event classes")
        # A diamond can inherit the same class twice. Both paths share a single codec.
        inherited: dict[type[DurableEvent | TransientEvent], None] = {}
        for base in bases:
            inherited.update(dict.fromkeys(base.emits))
        kinds = (*inherited, *declared)
        cls._validate_event_names(kinds)
        cls.emits = kinds
        # Older audit readers build an EventRegistry from e.g. Rules.events.
        cls.events = kinds
        for kind in declared:
            setattr(cls, kind.__name__, kind)

    @classmethod
    def _validate_event_names(cls, kinds: tuple[type[DurableEvent | TransientEvent], ...]) -> None:
        names: set[str] = set()
        for kind in kinds:
            if not isinstance(kind, type) or not issubclass(kind, DurableEvent | TransientEvent):
                raise TypeError(
                    f"{cls.__name__}.emits requires DurableEvent or TransientEvent classes"
                )
            name = kind.__name__
            if name in names:
                raise TypeError(f"Duplicate event name in {cls.__name__}.emits: {name}")
            # Inspect without invoking a tool, service or state descriptor.
            if inspect.getattr_static(cls, name, kind) is not kind:
                raise TypeError(f"Event name conflicts with plugin member {cls.__name__}.{name}")
            names.add(name)

    def _configured_copy(self) -> Self:
        if self.recipe is not self:
            raise TypeError("Configure the plugin recipe before mounting it")
        configured: Self = copy(self)
        if (
            configured is self
            or type(configured) is not type(self)
            or configured.recipe is not configured
        ):
            raise TypeError("Copying a plugin recipe must return a fresh recipe of the same class")
        return configured

    @classmethod
    def _configuration_schema(cls) -> type[BaseModel] | None:
        """Resolve model parameters through generic bases without evaluating annotations."""
        models = tuple(dict.fromkeys(Plugin._configuration_models(cls, {})))
        if not models:
            return None
        selected = next(
            (model for model in models if all(issubclass(model, other) for other in models)), None
        )
        if selected is None:
            raise TypeError("Plugin bases declare incompatible configuration models")
        return selected

    # Subclass creation in this module resolves configuration before module helpers exist.
    @staticmethod
    def _configuration_models(
        base: object, substitutions: dict[TypeVar, object]
    ) -> list[type[BaseModel]]:
        """Configuration models declared by Plugin[...] along a plugin's generic bases."""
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
                raise TypeError("Plugin[...] requires a Pydantic configuration model")
            return [model]
        bindings = dict(substitutions)
        parameters = vars(origin).get("__parameters__", ())
        for parameter, argument in zip(parameters, arguments, strict=bool(arguments)):
            bindings[parameter] = Plugin._resolve_type_argument(argument, substitutions)
        return [
            model
            for parent in get_original_bases(origin)
            for model in Plugin._configuration_models(parent, bindings)
        ]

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
                raise TypeError(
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
                raise TypeError(
                    f"{type(self).__name__}.{name}() must be async and accept "
                    "one scope: PluginScope parameter"
                )
        spec = super()._as_plugin_spec()
        if type(self).mcp_servers is not Plugin.mcp_servers:
            spec = replace(spec, needs=(*spec.needs, ToolRegistry))
        if type(self).installables is not Plugin.installables:
            spec = replace(spec, needs=(*spec.needs, InstallableRegistry))
        return spec

    async def _setup(self, scope: Scope) -> None:
        if type(self).installables is not Plugin.installables:
            await scope[InstallableRegistry].register(
                self.installables(), owner=scope.plugin_scope, plugin=type(self)
            )
        await self.setup(scope.plugin_scope)
        registry = scope.get(SkillRegistry)
        # Isolated test mounts have no prompt and therefore no skills.
        if registry is not None and type(self).skills is not Plugin.skills:
            await registry.activate(self.recipe, owner=scope)
        for server in self.mcp_servers():
            if not isinstance(server, MCPServerContribution):
                raise TypeError("mcp_servers() must return MCP server recipes")
            await server.register_mcp_tools(scope.plugin_scope, scope[ToolRegistry])

    async def _teardown(self, scope: Scope) -> None:
        await self.teardown(scope.plugin_scope)


def plugin_events(value: Plugin) -> tuple[type[DurableEvent | TransientEvent], ...]:
    """Keep reading legacy instance declarations for plugins without a class catalog."""
    if type(value).emits:
        return type(value).emits
    return value.events


class Service[T](Plugin):
    """Provide a typed instance as a normal, reversible plugin."""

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
