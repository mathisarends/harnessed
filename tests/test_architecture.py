import ast
import importlib
import importlib.util
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from harnessed.kernel import PluginStatus
from tests._kernel_recipe import kernel_recipe

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "harnessed"


def test_event_vocabulary_does_not_depend_on_runtime():
    live_and_persistence = {"codec.py", "completion.py", "live.py", "registry.py", "stream.py"}
    paths = [
        path for path in (PACKAGE / "events").glob("*.py") if path.name not in live_and_persistence
    ]
    assert paths
    violations = []
    for path in paths:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            elif isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            else:
                continue
            if any(
                module.startswith(
                    (
                        "harnessed.runtime",
                        "harnessed.sessions",
                        "harnessed.children",
                        "harnessed.approvals",
                        "harnessed.context",
                        "harnessed.output",
                    )
                )
                for module in modules
            ):
                violations.append(path.name)
    assert violations == []


def test_runtime_imports_between_packages_form_one_known_cycle():
    # smelt.yaml assigns these modules to a layer apart from their package.
    separate = (
        "events.codec",
        "events.completion",
        "events.live",
        "events.registry",
        "events.stream",
        "prompts.instructions",
        "skills.tools",
    )

    def unit(module: str) -> str:
        relative = module.removeprefix("harnessed.")
        return next(
            (name for name in separate if relative == name or relative.startswith(f"{name}.")),
            relative.split(".")[0],
        )

    edges: set[tuple[str, str]] = set()
    for path in PACKAGE.rglob("*.py"):
        source = ".".join(("harnessed", *path.relative_to(PACKAGE).with_suffix("").parts))
        source = source.removesuffix(".__init__")
        package = source if path.name == "__init__.py" else source.rpartition(".")[0]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        # Annotation-only imports may close a cycle, as Smelt's cycle check allows.
        annotations = {
            id(child)
            for node in ast.walk(tree)
            if isinstance(node, ast.If) and ast.unparse(node.test).endswith("TYPE_CHECKING")
            for child in ast.walk(node)
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or id(node) in annotations:
                continue
            target = importlib.util.resolve_name("." * node.level + (node.module or ""), package)
            if target.startswith("harnessed.") and unit(target) != unit(source):
                edges.add((unit(source), unit(target)))

    # Trim units that nothing imports or that import nothing until only cycles remain.
    remaining = edges
    trimmed: set[tuple[str, str]] = set()
    while trimmed != remaining:
        trimmed = remaining
        importers = {importer for importer, _ in trimmed}
        imported = {target for _, target in trimmed}
        remaining = {(a, b) for a, b in trimmed if a in imported and b in importers}

    # The registry recognizes the terminal stream event, whose result carries session state.
    assert remaining == {
        ("sessions", "events.registry"),
        ("events.registry", "events.live"),
        ("events.live", "events.completion"),
        ("events.completion", "output"),
        ("output", "sessions"),
    }


def test_runtime_components_and_hooks_do_not_reference_the_application_session():
    # Composition boundaries may name the application session.
    owners = {"runtime/session.py", "runtime/opener.py", "runtime/harness.py"}
    parts = ("runtime", "children", "approvals", "context", "output")
    hooks = ("hooks.py", "sessions/hooks.py", "tools/hooks.py", "models/hooks.py")
    paths = (
        *(path for part in parts for path in (PACKAGE / part).glob("*.py")),
        *(PACKAGE / hook for hook in hooks),
    )
    violations = [
        path.relative_to(PACKAGE).as_posix()
        for path in paths
        if path.relative_to(PACKAGE).as_posix() not in owners
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.ImportFrom)
        and (
            node.module == "harnessed.runtime.session"
            or (path.parent.name == "runtime" and node.level == 1 and node.module == "session")
        )
    ]
    assert violations == []


def test_optional_integrations_and_features_are_isolated():
    paths = tuple(PACKAGE.rglob("*.py"))
    assert paths
    for path in paths:
        relative = path.relative_to(PACKAGE).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            imported = []
            if isinstance(node, ast.Import):
                imported = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                package = ".".join(("harnessed", *path.relative_to(PACKAGE).parts[:-1]))
                imported = [
                    importlib.util.resolve_name("." * node.level + (node.module or ""), package)
                    if node.level
                    else node.module or ""
                ]
            for module in imported:
                if module == "harnessed.testing" or module.startswith("harnessed.testing."):
                    assert relative.startswith("testing/"), relative
                if module == "pydantic_ai" or module.startswith("pydantic_ai."):
                    assert relative.startswith("models/pydantic_ai/"), relative
                if module == "yaml":
                    assert relative == "skills/files.py", relative
                if module.split(".")[0] in {
                    "fastmcp",
                    "mcp",
                    "jsonschema",
                    "referencing",
                    "httpx",
                    "httpx2",
                    "anyio",
                }:
                    assert relative.startswith("plugins/mcp/"), relative
                if relative.startswith("plugins/") and relative != "plugins/__init__.py":
                    assert module != "harnessed.plugins", relative
                    if module.startswith("harnessed.plugins."):
                        feature = relative.split("/")[1].split(".")[0]
                        assert module.split(".")[2] == feature, relative


def test_sdk_import_keeps_optional_dependencies_unloaded():
    code = """
import sys
import harnessed

assert harnessed.events.Turn.EndedEvent.__module__ == 'harnessed.events.turn'
for package in ('httpx', 'httpx2', 'opentelemetry', 'pydantic_ai', 'mcp', 'fastmcp', 'yaml'):
    assert package not in sys.modules, package
"""
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_validation_is_explicit_and_otel_is_optional_and_isolated():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["dependencies"] == ["pydantic>=2.12,<3"]
    assert "otel" in project["optional-dependencies"]
    for path in PACKAGE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            else:
                continue
            if any(module.startswith("opentelemetry") for module in modules):
                assert path.relative_to(PACKAGE).as_posix() == "integrations/opentelemetry.py"


@pytest.mark.parametrize(
    "module",
    [
        "harnessed",
        "harnessed.errors",
        "harnessed.events",
        "harnessed.hooks",
        "harnessed.models",
        "harnessed.plugins",
        "harnessed.experimental",
        "harnessed.context",
        "harnessed.approvals",
        "harnessed.output",
        "harnessed.prompts",
        "harnessed.sessions",
        "harnessed.skills",
        "harnessed.tools",
        "harnessed.tracing",
    ],
)
def test_public_exports_resolve_to_their_canonical_classes_and_functions(module):
    facade = importlib.import_module(module)
    declarations = {}
    type_aliases = set()
    source = Path(facade.__file__).read_text(encoding="utf-8")
    for node in ast.parse(source).body:
        if isinstance(node, ast.ImportFrom):
            canonical = (
                importlib.util.resolve_name(
                    "." * node.level + (node.module or ""), facade.__package__
                )
                if node.level
                else node.module
            )
            for alias in node.names:
                if (name := alias.asname or alias.name) in facade.__all__:
                    if module == facade.__package__ and canonical.startswith(f"{module}."):
                        assert node.level == 1, (module, name)
                    declarations[name] = (canonical, alias.name)
        elif isinstance(node, ast.TypeAlias) and node.name.id in facade.__all__:
            type_aliases.add(node.name.id)
        elif isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in facade.__all__:
            declarations[node.name] = (module, node.name)
    assert set(declarations) | type_aliases == set(facade.__all__)
    for name, (canonical, attribute) in declarations.items():
        owner = importlib.import_module(canonical)
        expected = getattr(owner, attribute)
        assert getattr(facade, name) is expected
    assert facade.__all__ == sorted(set(facade.__all__))


def test_sdk_root_exports_application_and_plugin_authoring_names_only():
    import harnessed

    assert set(harnessed.__all__) == {
        "ActiveTurn",
        "Agent",
        "AgentBinder",
        "ReActLoop",
        "Approvals",
        "AutoReview",
        "Compaction",
        "Context",
        "ContextStrategy",
        "CurrentState",
        "Decision",
        "File",
        "FinalStepPolicy",
        "Harness",
        "Host",
        "Inject",
        "Instructions",
        "Image",
        "Limits",
        "Loop",
        "OutputContract",
        "Plugin",
        "PluginConfig",
        "PluginScope",
        "PluginState",
        "RunResult",
        "ServerSideCompaction",
        "Service",
        "Session",
        "SessionRunner",
        "Skill",
        "SkillSource",
        "SkillTools",
        "StepLimit",
        "StepSettings",
        "SystemPrompt",
        "TokenEstimates",
        "ToolContext",
        "ToolError",
        "Turns",
        "event",
        "events",
        "hook",
        "needs",
        "observes",
        "tool",
        "SessionStatus",
        "PluginValidation",
    }


def test_agent_is_built_from_public_names_only():
    """Agent adds no capability to a Harness, so an application can write its own."""
    facades = (
        "harnessed",
        "harnessed.errors",
        "harnessed.models",
        "harnessed.models.pydantic_ai",
    )
    public = {name for facade in facades for name in importlib.import_module(facade).__all__}
    tree = ast.parse((PACKAGE / "agent.py").read_text(encoding="utf-8"))
    imported = {
        alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("harnessed")
        for alias in node.names
    }
    assert imported
    assert imported - public == set()


def test_the_built_in_loop_drives_turns_through_the_loop_contract_only():
    """ReActLoop has no access a custom Loop lacks, so an application can write its own."""
    tree = ast.parse((PACKAGE / "runtime" / "react_loop.py").read_text(encoding="utf-8"))
    siblings = {
        node.module for node in tree.body if isinstance(node, ast.ImportFrom) and node.level == 1
    }
    assert siblings == {"loop", "options"}
    runtime = {
        node.module
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("harnessed.runtime")
    }
    assert runtime == set()


def test_the_runtime_reduces_history_through_the_context_strategy_only():
    """Without a context strategy nothing compacts; the session only offers the engine."""
    users = [
        path.name
        for path in (PACKAGE / "runtime").glob("*.py")
        if "CompactionManager" in path.read_text(encoding="utf-8")
    ]
    assert users == ["session.py"]
    session = (PACKAGE / "runtime" / "session.py").read_text(encoding="utf-8")
    mentions = [line.strip() for line in session.splitlines() if "CompactionManager" in line]
    assert mentions == [
        "from harnessed.context.compaction import CompactionManager",
        "scope.provide(CompactionManager, CompactionManager(scope, session))",
    ]


def test_kernel_scope_has_one_canonical_public_name():
    import harnessed.kernel as kernel

    assert kernel.Scope.__name__ == "Scope"
    assert kernel.ScopeClosed.__name__ == "ScopeClosed"
    assert not hasattr(kernel, "Context") and not hasattr(kernel, "ContextClosed")


def test_kernel_has_no_function_plugin_decorator():
    import harnessed.kernel as kernel

    assert "plugin" not in kernel.__all__
    assert not callable(getattr(kernel, "plugin", None))


async def test_session_exposes_its_kernel_scope_without_a_legacy_alias():
    from harnessed import Agent
    from harnessed.kernel import Scope
    from harnessed.testing import ScriptedModel

    async with Agent(model=ScriptedModel([])).session() as session:
        assert isinstance(session.scope, Scope)
        assert not hasattr(session, "ctx")


@pytest.mark.parametrize(
    "name", ["SystemMessage", "UserMessage", "AssistantMessage", "ToolMessage"]
)
def test_message_facade_uses_explicit_canonical_names_without_aliases(name: str) -> None:
    import harnessed.models as models
    import harnessed.models.messages as messages

    assert getattr(models, name) is getattr(messages, name)


@pytest.mark.parametrize("name", ["System", "User", "Assistant", "ToolReply"])
def test_message_variants_have_no_transitional_aliases(name: str) -> None:
    import harnessed.models as models
    import harnessed.models.messages as messages

    assert not hasattr(messages, name) and not hasattr(models, name)


def test_plugins_facade_exports_only_names_the_plugin_modules_define():
    import harnessed.plugins as plugins

    assert [
        name
        for name in plugins.__all__
        if not getattr(plugins, name).__module__.startswith("harnessed.plugins.")
    ] == []


def test_package_root_has_only_public_entrypoints_and_no_transition_modules():
    assert {path.name for path in PACKAGE.glob("*.py")} == {
        "__init__.py",
        "agent.py",
        "auto_review.py",
        "errors.py",
        "hooks.py",
        "plugin.py",
        "tracing.py",
    }
    assert (PACKAGE / "events" / "__init__.py").is_file()
    assert not (PACKAGE / "core" / "__init__.py").exists()
    assert not (PACKAGE / "std").exists()
    assert not (PACKAGE / "adapters").exists()
    assert not (PACKAGE / "seams").exists()
    for name in ("_context", "agents", "observe", "permissions", "tools"):
        assert not (PACKAGE / "plugins" / name).exists()


async def test_typed_keys_have_identity_and_work_with_temporal_needs():
    from harnessed.kernel import Key, Scope

    first, second = Key[str]("backend"), Key[str]("backend")
    seen = []

    @kernel_recipe(needs=[first])
    async def feature(scope):
        seen.append(scope[first])
        yield

    async with Scope() as scope:
        scope.provide(second, "other")
        handle = await scope.plugin(feature())
        assert handle.status == PluginStatus.WAITING
        remove = scope.provide(first, "one")
        await scope.settle()
        assert seen == ["one"] and scope[second] == "other"
        await remove()
        await scope.settle()
        assert handle.status == PluginStatus.WAITING


async def test_kernel_registration_recipes_extend_lifetimes_without_agent_imports():
    from harnessed.kernel import PluginBase as Plugin
    from harnessed.kernel import Scope

    class Sink:
        def __init__(self):
            self.callbacks = []

    class CallbackRegistration:
        needs = (Sink,)

        def mount(self, scope, callback):
            callbacks = scope[Sink].callbacks
            callbacks.append(callback)
            scope.effect(lambda: callbacks.remove(callback))

    def callback(fn):
        fn._harnessed_registrations = (CallbackRegistration(),)
        return fn

    class Feature(Plugin):
        @callback
        def answer(self):
            return 42

    async with Scope() as scope:
        sink = Sink()
        remove = scope.provide(Sink, sink)
        handle = await scope.plugin(Feature())
        assert sink.callbacks[0]() == 42
        await remove()
        await scope.settle()
        assert sink.callbacks == [] and handle.status == PluginStatus.WAITING
