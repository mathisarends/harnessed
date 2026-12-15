# Project-defined rules

Define a local rule when your project needs its own convention. For example,
require domain modules to read the time through your team's clock API. The
matcher can use the layer assignments already declared in your policy.

## Define a rule

```python
# tools/smelt_rules.py
from smelt.rules import Rule, calls

domain_clock = Rule(
    name="acme/domain-clock",
    match=calls.to("datetime.datetime.now").in_layer("domain"),
    message="The domain layer reads the system clock directly.",
    guide="Read the current time through acme.clock.now().",
)

rules = [domain_clock]
```

Import `Rule` and `calls` from `smelt.rules`. Smelt runs the module and reads
the list named `rules`. The qualified name identifies a rule across files and
commands, so renaming the Python variable preserves suppressions and debt.
The finding points to the offending call and shows `message`.
`smelt context TARGET --guide` shows `guide` when the rule is active and the
target belongs to the domain layer, even for a planned module.

## Load the module and select its rules

Add the following to the project's existing root `smelt.yml`:

```yaml
plugins:
  - ./tools/smelt_rules.py

rules:
  acme/domain-clock: warning
```

Smelt resolves the path relative to the configuration file, registers the
exports and then validates the rule selection. Loading a file makes its rules
available for `smelt rules` and `smelt explain`. The usual selection and
severity settings determine which findings appear in a check. An unknown
rule, missing plugin file, failing module, invalid export or duplicate identity
is a configuration error that names the file and, where known, the line. Use a
namespace distinct from built-in families.

## Match references and exclude modules

Use a reference matcher to apply a convention to every resolved load of a
name or attribute. Combine it with an exclusion to limit where the convention
applies.

```python
from smelt.rules import Rule, references

environment_access = Rule(
    name="acme/environment-access",
    match=references.to("os.environ").outside("acme.settings"),
    message="Environment variables are read outside the settings package.",
    guide="Read environment variables through the settings API.",
)

rules = [environment_access]
```

`references.to("os.environ")` covers subscripting, membership tests, passing the
mapping as a value and using it as the receiver of `.get(...)`. It also recognizes
`from os import environ as env`. It reports the matching expression once per
load. Imports and assignment targets are outside the match.

Both matcher types accept `.outside("acme.settings", "acme.bootstrap")`. Each
argument names a module or package. The exclusion covers the named module and
its descendants, so `acme.settings_extra` remains in scope. `.outside(...)` can
be combined with `.in_layer(...)` in either order. `smelt explain` shows the
matcher and its scope.

## Execute matchers in Rust

The example describes two operations: resolve calls to a qualified name, and
restrict them to modules assigned to a layer. Running the module produces a
validated matcher description once per policy snapshot. The native checker uses its
module classification, syntax and binding information to evaluate active
matchers together. Rules targeting the same call can share candidate lookup.
Each emitted finding enters the normal severity, suppression, debt and
reporting pipeline. Projects without plugins keep the native fast path.

The first matcher covers direct, statically resolved calls through ordinary
imports and aliases. Unresolved receivers and shadowed names are skipped.
These examples assume the rule is selected as a
warning and `--fail-on warning`:

| Module layer | Source | Expected result |
| --- | --- | --- |
| domain | `from datetime import datetime as DT` followed by `DT.now()` | One warning at the call, exit 1 |
| infrastructure | The same import and call | Clean, exit 0 |
| domain | `invoice.now()` on an unknown receiver | Clean, exit 0 |
| domain | `DT.now()` where a parameter named `DT` shadows the import | Clean, exit 0 |

For staged checks, Smelt reads the configuration, listed rule modules and
analyzed Python files from the Git index. Changed checks compare both source
snapshots using the same current rule definitions. Use the same qualified rule
name in reports, inline suppressions, debt and CLI selectors.

## Write the module as ordinary Python

Smelt runs each listed module and reads its `rules` list, so helpers, constants
and loops can build the rules:

```python
from smelt.rules import Rule, calls

CLOCKS = {"clock": "datetime.datetime.now", "timer": "time.time"}

rules = [
    Rule(
        name=f"acme/domain-{name}",
        match=calls.to(target).in_layer("domain"),
        message=f"The domain layer reads the system {name} directly.",
        guide="Read the current time through acme.clock.",
    )
    for name, target in CLOCKS.items()
]
```

Every command that loads the policy runs the listed modules, including `check`,
`rules`, `explain` and `context`. List only files you trust like the project's
own code, and keep them free of side effects. Smelt runs no other project code.
Text a module prints goes to stderr, so reports on stdout stay parseable.

The module's own imports resolve in the environment that runs Smelt. A staged
check reads the listed module from the Git index, but modules it imports come
from the working tree. Plugin paths must name `.py` files inside the project.
A root policy can inherit its plugin list from a local `extends` base.

Both matchers check production modules. Adding
`.in_layer("domain")` restricts it to that architecture layer. The checker
resolves unambiguous module-level imports. It skips names rebound anywhere in
the file and wildcard imports. This conservative rule can leave uses
unreported even when shadowing occurs in a different function.

Inspect the registered rule with `smelt explain acme/domain-clock`, run it
on its own with `smelt check --select acme/domain-clock`, and preview its
writing instruction with `smelt context app.domain.service --guide`.
