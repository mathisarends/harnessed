# typing/prefer-named-mapping-key

Mappings of one project class use str keys in three or more modules.

- **Category:** typing
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Name a str key with a type alias when modules share a mapping of a project class, such as dict[RunId, RunSummary] with type RunId = str
- **Smell:** A reader cannot tell from the signature which string the mapping is indexed by.
- **No smell:** Independent indexes of one class, or a key that the class or parameter name makes obvious; suppress the finding with that reason.
- **Fix:** Declare one type alias of str for the shared key and use it in every location that --verbose lists.

## Why

Mapping[str, RunSummary] does not say whether the key is the run ID, the job name or the source path. Every module that receives the mapping has to look that up where it is filled. This opt-in hint reads the parameters, results and class attributes of production code and groups mappings with str keys by the project class they hold, within one root package. It reports a group once, at its first annotation, when at least three modules declare one, and lists every location. Imports, re-exports, aliases of the class, quoted annotations, optional unions and Annotated are resolved, so two classes that only share a name stay apart. A key declared through a type alias or NewType is named already, and so is a mapping behind an alias of its own. Local variables, instance attributes, ClassVar, collections of mappings, values of other types and tests stay quiet. The check cannot see what a key means: one class may be indexed by ID in one module and by name in another.

## Bad

```python
# storage.py
def load_summaries() -> dict[str, RunSummary]: ...

# processing.py
def process(known: Mapping[str, RunSummary] | None = None) -> None: ...

# report.py
class Report:
    summaries: Mapping[str, RunSummary]
```

## Good

```python
# domain.py
type RunId = str

# storage.py
def load_summaries() -> dict[RunId, RunSummary]: ...

# processing.py
def process(known: Mapping[RunId, RunSummary] | None = None) -> None: ...

# report.py
class Report:
    summaries: Mapping[RunId, RunSummary]
```

## How to fix

Read where each mapping is filled and looked up. If they share one key, declare a type alias beside the class, or reuse the name the project already has, and use it in each location. Keep dict and Mapping as they are. Use TypeAlias where the project supports Python versions before 3.12, and NewType only when the producers can be updated too. Name separate indexes separately. The rule does not suggest a name and performs no rewrite.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain typing/prefer-named-mapping-key`.
