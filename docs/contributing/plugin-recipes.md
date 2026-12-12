# Plugin recipes, dependencies and explicit instructions

A recipe describes what to mount. Each activation gets its own instance,
state and cleanup. The application supplies services, and the kernel binds
them before setup.

## Choose a dependency

| Declaration | Lifetime |
| --- | --- |
| `database = needs(Database)` | Required for activation and stable through cleanup. |
| `cache = observes(Cache)` | Bound to the service or `None`. A provider change rebuilds the activation. |
| `needs=(Readiness,)` | Required for activation without a bound attribute. |
| `ctx: Inject[ToolContext]` | Supplied for one invocation and excluded from the model's tool schema. |

The application's `model` and `database` below are already configured objects.
The application selects the implementations for the plugin's dependencies.

```python
from typing import Protocol

from harnessed import Agent, Inject, Plugin, Service, ToolContext, needs, observes, tool


class Database(Protocol):
    async def lookup(self, key: str) -> str:
        """Return the stored value for a key."""
        ...


class Cache(Protocol):
    def get(self, key: str) -> str | None:
        """Return a cached value or None on a miss."""
        ...


class Lookup(Plugin):
    database = needs(Database)
    cache = observes(Cache)

    @tool(readonly=True)
    async def lookup(self, key: str, *, ctx: Inject[ToolContext]) -> str:
        await ctx.progress(f"Looking up {key}")
        cached = self.cache.get(key) if self.cache is not None else None
        return cached if cached is not None else await self.database.lookup(key)


agent = Agent(model=model, plugins=[Service(Database, database), Lookup()])
async with agent.session() as session:
    result = await session.run("Look up customer 42.")
    explanation = session.tools.explain("lookup")
```

Only `key` appears in the model's argument schema. The cache may be absent. A
missing database prevents normal session startup with a named dependency error
before any model request. No extra `needs=(Database,)` declaration is necessary.
For a single operation, `await agent.run(...)` owns the session automatically.

An invocation dependency affects the availability of its tool. An activation
dependency affects the whole plugin, including its state. Keep lifecycle
services in fields so setup and teardown see the same provider. See
[plugin scope](plugin-scope.md) for resource ownership.

## Recipe and activation ownership

`create_instance() -> Self` replays the outermost constructor arguments.
Caller-owned inputs retain their identity. Constructor-created containers and
`PluginState` values are fresh for each activation. Keep constructors
repeatable and acquire resources during setup.

`Plugin[MyConfig]` declares the runtime schema and typed `self.config`.
Pass a frozen model with `config=MyConfig(...)`. State and dependencies
remain available until cleanup finishes. A prepared call stays bound to
its original tool registration.

## Instructions

`Plugin.instructions()` returns configuration-derived text, an `Instructions`
value or a tuple of sections. The agent collects these contributions in
plugin order after the application's instructions. Session-dependent content
belongs in an instruction factory. Use `PrepareRequest` for context that
belongs to one model request. See [context](../guides/context.md).

## Runtime mounts and tests

A runtime mount adds its activation-owned instructions to the system prompt and
removes them on teardown. Listed plugins supply the fixed prompt blocks. Events
remain independent typed contracts and subscriptions add no producer dependencies.
Codec lifetime is independent of active listeners.

`harnessed.testing.mount_plugin(recipe, services=(Service(Contract, fake),))`
provides a small typed activation fixture, including a tool registry and guaranteed
cleanup. It needs no model, agent or prompt evaluation. `PluginHandle.instance`
exposes the current activation for kernel consumers.
