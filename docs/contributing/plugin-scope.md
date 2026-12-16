# Plugin scope and resource ownership

The application composes a session. Each plugin activation owns its resources
and registrations through a `PluginScope` imported from `harnessed`. The view
delegates to one kernel `Scope`, so registrations, hooks and cleanup share
the activation's lifetime. Python code still runs with the host's privileges.

## Choose the owner

| Operation | Ownership |
| --- | --- |
| `await scope.enter(manager)` | Acquire a resource and arrange for its exit when the activation ends. |
| `scope.effect(cleanup)` | Retain an undo function for work the plugin has already done. |
| `scope.provide(...)`, `scope.on(...)`, `scope.register(...)` | Keep services, hooks and integration registrations visible while their owner is active. |
| `scope[key]` | Look up a service for an integration. Declare stable activation dependencies with `needs` or `observes`. |

For example, enter a browser connection with `scope.enter`. If a library
returns an unsubscribe function, pass it to `scope.effect` immediately.
Registering cleanup at acquisition lets the kernel unwind a partial setup.

## Lifecycle guarantees

`setup(self, scope: PluginScope)` and `teardown(self, scope: PluginScope)`
are coroutines that receive the same view. The kernel makes registrations
visible after successful activation and runs cleanup in reverse order.
Dependencies and activation state remain accessible through cleanup.
External I/O and events sent during setup can outlive a failed activation.

Integration registries use `RegistrationState.active` to decide visibility
and `RegistrationState.activate()` to invoke callbacks in the owner's context.
A prepared tool call retains its original registration through dispatch.

## Prompts and events

An `Instructions.from_factory` callback receives the session's view for fixed
instructions and the activation's view for runtime contributions. The owner
determines when resources acquired by the callback close.

Use `scope.on()` and `scope.dispatch()` for kernel hooks. Declare session
events with `Plugin.emits` and publish them through `SessionContext.emit()`.
Recorded events enter the session log. Transient events reach live listeners.

See the [lifecycle guide](../guides/plugins.md#activation-scope-and-lifecycle-contract)
for examples and the [SDK reference](../reference/sdk.md#session-tool-inspection-and-plugin-services)
for the complete API.
