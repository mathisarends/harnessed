import ast
import hashlib
import logging
import re
import sys
import traceback
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from itertools import count
from pathlib import Path
from types import ModuleType
from typing import Annotated, NamedTuple, override

from pydantic import BaseModel, ConfigDict, Field

from harnessed.kernel import PluginScope, PluginState, hook, needs, run_sync
from harnessed.prompts import Instructions
from harnessed.runtime.hooks import SessionOpened
from harnessed.runtime.mounts import SessionMounts
from harnessed.runtime.plugin import Plugin, PluginConfig, plugin_events
from harnessed.sessions import SessionContext, SessionValue
from harnessed.tools import ToolError, tool

logger = logging.getLogger(__name__)

_NAME_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
_MODULE_PREFIX = "harnessed_extensions"
_MAX_FAILURE_CHARS = 4000
_MAX_DESCRIPTION_CHARS = 200
# Every import gets a module name of its own, so sessions never share extension modules.
_LOADS = count(1)

type ExtensionName = Annotated[
    str,
    Field(pattern=_NAME_PATTERN, description="The extension's file name without .py"),
]


class ExtensionAction(StrEnum):
    """Stable approval keys for the extension tools."""

    LOAD = "load"
    UNLOAD = "unload"
    LIST = "list"


class ExtensionRecord(BaseModel):
    """A loaded extension as the session remembers it across reopening."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    version: str


@dataclass(frozen=True, slots=True)
class ExtensionStatus:
    """An extension file or loaded extension.

    ``version`` is the loaded content hash. ``description`` is the first line of
    the file's module docstring, so a session can choose among files it did not write.
    """

    name: str
    path: str
    loaded: bool
    version: str | None = None
    description: str | None = None


class ExtensionsConfig(PluginConfig):
    directory: Path


class _Source(NamedTuple):
    text: str
    version: str


class _Imported(NamedTuple):
    plugin: Plugin
    module: str


class Extensions(Plugin[ExtensionsConfig], slot="extensions"):
    """Let the agent load, replace and unload plugins it writes into one directory.

    Each ``<name>.py`` defines one ``Plugin``. A loaded extension is mounted like
    any other plugin: its tools reach the next model request and its instructions
    join the system prompt, which can affect provider prompt caching.
    Extension code runs in this process with the application's
    privileges; gate ``ExtensionAction.LOAD`` with approvals where that matters.
    """

    mounts = needs(SessionMounts)
    context = needs(SessionContext)
    manifest = SessionValue(list[ExtensionRecord], key="harnessed.extensions", default=[])
    modules = PluginState[dict[str, str]](dict)

    def __init__(self, directory: str | Path) -> None:
        super().__init__(config=ExtensionsConfig(directory=Path(directory)))

    def instructions(self) -> Instructions:
        directory = self.config.directory.as_posix()
        return Instructions(
            title="Extensions",
            text=(
                "You can give yourself new tools while you work. Write a Python file "
                f"<name>.py into {directory}, then call load_extension with that name. "
                "The file must define exactly one harnessed.Plugin subclass whose "
                "constructor takes no arguments and which declares no custom events. "
                "Its @tool methods are your tools from the next step on, and the "
                "text its instructions() method returns is added to your "
                "instructions. Loading a name again replaces the loaded version; a file "
                "that fails to import leaves the loaded version in place. Call "
                "unload_extension to remove an extension you no longer need. Start "
                "the file with a one-line docstring that says what it gives you. "
                "Files left by earlier sessions stay in the directory and are not "
                "loaded; list_extensions shows each file's name, path and description.\n\n"
                '"""Count the words in a text."""\n\n'
                "from harnessed import Plugin, tool\n\n\n"
                "class WordCount(Plugin):\n"
                "    @tool(readonly=True)\n"
                "    async def word_count(self, text: str) -> int:\n"
                '        """Count the words in a text."""\n'
                "        return len(text.split())"
            ),
        )

    @override
    async def setup(self, scope: PluginScope) -> None:
        await run_sync(partial(self.config.directory.mkdir, parents=True, exist_ok=True))

    @override
    async def teardown(self, scope: PluginScope) -> None:
        # The session keeps its manifest, so reopening restores what was loaded.
        for name in tuple(self.modules):
            await self._unmount(name)

    @hook(SessionOpened)
    async def restore(self, event: SessionOpened) -> None:
        """Load again what this session had loaded, dropping extensions that no longer load."""
        for record in self.manifest.get():
            try:
                await self._load(record.name)
            except ToolError as error:
                logger.warning(
                    "Extension %s was not restored in session %s: %s",
                    record.name,
                    event.session.id,
                    error,
                )
                await self._forget(record.name)

    @tool(action=ExtensionAction.LOAD)
    async def load_extension(self, name: ExtensionName) -> str:
        """Load <name>.py from the extensions directory, replacing a loaded version of it."""
        return await self._load(name)

    @tool(action=ExtensionAction.UNLOAD)
    async def unload_extension(self, name: ExtensionName) -> str:
        """Remove a loaded extension together with its tools and instructions."""
        if name not in self.modules:
            raise ToolError(f"Extension {name!r} is not loaded")
        await self._unmount(name)
        await self._forget(name)
        return f"Unloaded extension {name!r}. Its tools are gone from the next step on."

    @tool(action=ExtensionAction.LIST, readonly=True)
    async def list_extensions(self) -> Sequence[ExtensionStatus]:
        """List extensions with their names, source paths, descriptions and loaded versions."""
        directory = self.config.directory.absolute()
        files = await run_sync(partial(_extension_files, directory))
        versions = {record.name: record.version for record in self.manifest.get()}
        statuses: list[ExtensionStatus] = []
        for name in sorted({*files, *self.modules}):
            loaded = name in self.modules
            version = versions.get(name) if loaded else None
            path = directory / f"{name}.py"
            status = ExtensionStatus(
                name, path.as_posix(), loaded=loaded, version=version, description=files.get(name)
            )
            statuses.append(status)
        return statuses

    async def _load(self, name: str) -> str:
        path = self.config.directory / f"{name}.py"
        try:
            source = await run_sync(partial(_read_source, path))
        except (OSError, UnicodeDecodeError) as error:
            raise ToolError(f"Cannot read extension file {path.as_posix()}: {error}") from error
        if name in self.modules and self._version(name) == source.version:
            return f"Extension {name!r} is already loaded at version {source.version}."
        try:
            imported = await run_sync(partial(_import_plugin, name, path, source))
        except ToolError:
            raise
        except Exception as error:
            # Extension source is model-written code; any failure goes back to the model.
            summary = f"Extension {name!r} could not be imported"
            raise ToolError(_failure(summary, error, path)) from error
        if name in self.modules:
            await self._unmount(name)
        before = self.context.tools.names
        try:
            await self.mounts.mount(_mount_name(name), imported.plugin)
        except Exception as error:
            # Setup and registration run model-written code; report the failure to the model.
            sys.modules.pop(imported.module, None)
            await self._forget(name)
            summary = f"Extension {name!r} could not be mounted and is not loaded"
            raise ToolError(_failure(summary, error, path)) from error
        self.modules[name] = imported.module
        record = ExtensionRecord(name=name, version=source.version)
        await self.manifest.update(lambda records: [*_without(records, name), record])
        added = sorted(self.context.tools.names - before)
        tools = ", ".join(added) if added else "none"
        return (
            f"Loaded extension {name!r} at version {source.version}. "
            f"New tools from the next step on: {tools}."
        )

    async def _unmount(self, name: str) -> None:
        module = self.modules.pop(name)
        mount = _mount_name(name)
        if mount in self.mounts:
            await self.mounts.unmount(mount)
        sys.modules.pop(module, None)

    async def _forget(self, name: str) -> None:
        await self.manifest.update(lambda records: _without(records, name))

    def _version(self, name: str) -> str | None:
        return next((item.version for item in self.manifest.get() if item.name == name), None)


def _mount_name(name: str) -> str:
    return f"extension:{name}"


def _without(records: list[ExtensionRecord], name: str) -> list[ExtensionRecord]:
    return [record for record in records if record.name != name]


def _extension_files(directory: Path) -> dict[str, str | None]:
    """Map each extension file's name to its description."""
    return {
        path.stem: _description(path)
        for path in directory.glob("*.py")
        if re.fullmatch(_NAME_PATTERN, path.stem)
    }


def _description(path: Path) -> str | None:
    """The first line of the module docstring, read without running the file."""
    try:
        docstring = ast.get_docstring(ast.parse(path.read_text(encoding="utf-8")))
    except (OSError, SyntaxError, ValueError):
        # An unreadable or broken file is still listed; loading it reports the cause.
        return None
    if docstring is None:
        return None
    first = docstring.strip().partition("\n")[0]
    if first == "":
        return None
    return first[:_MAX_DESCRIPTION_CHARS]


def _read_source(path: Path) -> _Source:
    data = path.read_bytes()
    return _Source(data.decode("utf-8"), hashlib.sha256(data).hexdigest()[:12])


def _import_plugin(name: str, path: Path, source: _Source) -> _Imported:
    """Execute the source as a module of its own and construct its single plugin.

    Compiling the hashed text, instead of importing the path, guarantees that the
    version reported to the model is the code that runs.
    """
    module = ModuleType(f"{_MODULE_PREFIX}.{name}_{source.version}_{next(_LOADS)}")
    module.__file__ = str(path)
    # Dataclasses, Pydantic and typing resolve a class's module through sys.modules.
    sys.modules[module.__name__] = module
    try:
        exec(compile(source.text, str(path), "exec"), module.__dict__)
        plugin = _plugin_class(module)()
        if plugin_events(plugin):
            raise ToolError("An extension cannot declare custom events; remove its events.")
        return _Imported(plugin, module.__name__)
    except BaseException:
        sys.modules.pop(module.__name__, None)
        raise


def _plugin_class(module: ModuleType) -> type[Plugin]:
    found = [value for value in vars(module).values() if _defined_plugin(value, module)]
    if len(found) != 1:
        raise ToolError(
            "An extension file must define exactly one Plugin subclass; "
            f"this one defines {len(found)}."
        )
    return found[0]


def _defined_plugin(value: object, module: ModuleType) -> bool:
    """Whether the module itself defines this plugin class, as opposed to importing it."""
    if not isinstance(value, type) or not issubclass(value, Plugin):
        return False
    return value.__module__ == module.__name__


def _failure(summary: str, error: Exception, path: Path) -> str:
    """Describe a failure with the traceback frames that lie in the extension file."""
    frames = [
        frame for frame in traceback.extract_tb(error.__traceback__) if frame.filename == str(path)
    ]
    lines = [*traceback.format_list(frames), *traceback.format_exception_only(error)]
    detail = "".join(lines).rstrip()
    return f"{summary}:\n{detail[-_MAX_FAILURE_CHARS:]}"
