import logging
import traceback
from collections.abc import Sequence, Set
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from pathlib import Path, PurePath
from typing import Annotated, override

from pydantic import BaseModel, ConfigDict, Field

from harnessed.errors import ExecutableError, HarnessedError
from harnessed.filesystem import FilesystemBackend
from harnessed.hooks import SessionOpened
from harnessed.kernel import PluginScope, PluginState, hook, needs, observes, run_sync
from harnessed.plugin import ExecutableInstaller, Plugin, PluginConfig
from harnessed.prompts import Instructions, SystemPrompt, SystemPromptStore
from harnessed.prompts.values import PromptComposition
from harnessed.runtime.mounts import SessionMounts
from harnessed.sessions import SessionContext, SessionValue
from harnessed.tools import ToolError, tool

from .files import NAME_PATTERN, ExtensionFiles
from .imports import ExtensionImports
from .sources import ExtensionSources

logger = logging.getLogger(__name__)

_MAX_FAILURE_CHARS = 4000

type ExtensionName = Annotated[
    str,
    Field(pattern=NAME_PATTERN, description="The extension's file name without .py"),
]


class ExtensionAction(StrEnum):
    LOAD = "load"
    UNLOAD = "unload"
    LIST = "list"


class ExtensionRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    version: str


@dataclass(frozen=True, slots=True)
class ExtensionStatus:
    name: str
    path: str
    loaded: bool
    version: str | None = None
    description: str | None = None
    failure: str | None = None


@dataclass(frozen=True, slots=True)
class LoadedExtension:
    plugin: Plugin
    imports: ExtensionImports
    sources: ExtensionSources


class ExtensionsConfig(PluginConfig):
    directory: Path


class Extensions(Plugin[ExtensionsConfig], slot="extensions"):
    mounts = needs(SessionMounts)
    context = needs(SessionContext)
    prompt = needs(SystemPromptStore)
    filesystem = observes(FilesystemBackend)
    installer = observes(ExecutableInstaller)
    manifest = SessionValue(list[ExtensionRecord], key="harnessed.extensions", default=[])
    loaded = PluginState[dict[str, LoadedExtension]](dict)
    failures = PluginState[dict[str, str]](dict)

    def __init__(self, directory: str | Path) -> None:
        super().__init__(config=ExtensionsConfig(directory=Path(directory)))

    @override
    async def setup(self, scope: PluginScope) -> None:
        await run_sync(partial(self.config.directory.mkdir, parents=True, exist_ok=True))
        files = self._files()
        guide = Instructions(title="Extensions", text=_guide(files.shown))
        document = SystemPrompt(guide, format=self.prompt.format)
        composition = PromptComposition(document)
        text = await composition.render()
        self.prompt.section(text, owner=scope)

    @override
    async def teardown(self, scope: PluginScope) -> None:
        for name in tuple(self.loaded):
            await self._remove(name)

    @hook(SessionOpened)
    async def restore(self, event: SessionOpened) -> None:
        files = self._files()
        try:
            await files.publish()
        except (OSError, ValueError, HarnessedError) as error:
            logger.warning(
                "Extension files were not copied into the workspace of session %s: %s",
                event.session.id,
                error,
            )
        for record in self.manifest.get():
            try:
                await self._load(record.name, stored=True)
            except ToolError as error:
                self.failures[record.name] = str(error)
                logger.warning(
                    "Extension %s was not restored in session %s: %s",
                    record.name,
                    event.session.id,
                    error,
                )

    @tool(
        action=ExtensionAction.LOAD,
        timeout_seconds=600,
        description=(
            "Load <name>.py from the extensions directory, replacing a loaded version of it."
        ),
    )
    async def load_extension(self, name: ExtensionName) -> str:
        return await self._load(name)

    @tool(
        action=ExtensionAction.UNLOAD,
        description="Remove a loaded extension together with its tools and instructions.",
    )
    async def unload_extension(self, name: ExtensionName) -> str:
        if name not in self.loaded and name not in self.failures:
            raise ToolError(f"Extension {name!r} is not loaded")
        await self._remove(name)
        self.failures.pop(name, None)
        await self.manifest.update(lambda records: _without(records, name))
        return f"Unloaded extension {name!r}. Its tools are gone from the next step on."

    @tool(
        action=ExtensionAction.LIST,
        readonly=True,
        description=(
            "List extensions with their names, source paths, descriptions, loaded versions "
            "and the reason if one could not be restored."
        ),
    )
    async def list_extensions(self) -> Sequence[ExtensionStatus]:
        files = self._files()
        descriptions = await files.descriptions()
        statuses: list[ExtensionStatus] = []
        for name in sorted({*descriptions, *self.loaded, *self.failures}):
            extension = self.loaded.get(name)
            status = ExtensionStatus(
                name,
                (files.shown / f"{name}.py").as_posix(),
                loaded=extension is not None,
                version=None if extension is None else extension.sources.version,
                description=descriptions.get(name),
                failure=self.failures.get(name),
            )
            statuses.append(status)
        return statuses

    def _files(self) -> ExtensionFiles:
        return ExtensionFiles(self.config.directory, self.filesystem)

    async def _load(self, name: str, *, stored: bool = False) -> str:
        files = self._files()
        path = (files.shown / f"{name}.py").as_posix()
        try:
            sources = await (files.stored(name) if stored else files.edited(name))
        except OSError as error:
            reason = error if error.strerror is None else error.strerror
            raise ToolError(f"Cannot read extension file {path}: {reason}") from error
        except (SyntaxError, ValueError) as error:
            raise ToolError(_failure(f"Extension {name!r} could not be imported", error)) from error
        loaded = self.loaded.get(name)
        if loaded is not None and loaded.sources.version == sources.version:
            return f"Extension {name!r} is already loaded at version {sources.version}."
        extension = await run_sync(partial(_open, sources, self.config.directory))
        installed = await self._prepare(extension, loaded)
        added = await self._replace(name, extension)
        self.failures.pop(name, None)
        record = ExtensionRecord(name=name, version=sources.version)
        if record not in self.manifest.get():
            await self.manifest.update(lambda records: [*_without(records, name), record])
        tools = ", ".join(sorted(added)) if added else "none"
        report = [
            f"Loaded extension {name!r} at version {sources.version}.",
            f"New tools from the next step on: {tools}.",
        ]
        if installed:
            report.append(f"Installed: {', '.join(installed)}.")
        return " ".join(report)

    async def _prepare(
        self, extension: LoadedExtension, previous: LoadedExtension | None
    ) -> tuple[str, ...]:
        try:
            executables = extension.plugin.executables()
            if not executables:
                return ()
            if self.installer is None:
                raise ExecutableError("Executables require a workspace that runs commands")
            replacing = () if previous is None else previous.plugin.executables()
            return await self.installer.prepare(executables, replacing=replacing)
        except BaseException as error:
            extension.imports.close()
            if not isinstance(error, Exception):
                raise
            summary = f"Extension {extension.sources.name!r} could not be prepared"
            raise ToolError(_failure(summary, error, extension.sources)) from error

    async def _replace(self, name: str, extension: LoadedExtension) -> Set[str]:
        previous = self.loaded.get(name)
        try:
            await self._unmount(name)
            before = self.context.tools.names
            await self.mounts.mount(_mount_name(name), extension.plugin)
            files = self._files()
            await files.store(extension.sources)
        except BaseException as error:
            await self._unmount(name)
            extension.imports.close()
            outcome = await self._reinstate(name, previous)
            if not isinstance(error, Exception):
                raise
            summary = f"Extension {name!r} could not be mounted{outcome}"
            raise ToolError(_failure(summary, error, extension.sources)) from error
        self.loaded[name] = extension
        if previous is not None:
            previous.imports.close()
        return self.context.tools.names - before

    async def _reinstate(self, name: str, previous: LoadedExtension | None) -> str:
        if previous is None:
            return " and is not loaded"
        version = previous.sources.version
        try:
            await self.mounts.mount(_mount_name(name), previous.plugin)
        except Exception as error:
            logger.warning("Extension %s could not be mounted again", name, exc_info=error)
            self.failures[name] = _failure(
                f"Version {version} could not be mounted again", error, previous.sources
            )
            await self._remove(name)
            return f" and version {version} could not be mounted again"
        return f"; version {version} is loaded again"

    async def _remove(self, name: str) -> None:
        extension = self.loaded.pop(name, None)
        await self._unmount(name)
        if extension is not None:
            extension.imports.close()

    async def _unmount(self, name: str) -> None:
        mount = _mount_name(name)
        if mount not in self.mounts:
            return
        try:
            await self.mounts.unmount(mount)
        except Exception as error:
            logger.warning("Extension %s failed while it was removed", name, exc_info=error)


def _guide(directory: PurePath) -> str:
    return (
        "You can give yourself new tools while you work. Write a Python file "
        f"<name>.py into {directory.as_posix()}, then call load_extension with that name. "
        "The file must define exactly one harnessed.Plugin subclass whose "
        "constructor takes no arguments. "
        "Its @tool methods are your tools from the next step on, each "
        "described by its @tool(description=...) text, and the "
        "text its instructions() method returns is added to your "
        "instructions. It can import other Python files from the same directory. "
        "After editing the extension or a file it imports, call load_extension "
        "again to activate the changes. If it needs a command-line program, "
        "override executables() and return a list such as "
        "[harnessed.Executable('yt-dlp', install='uv tool install yt-dlp')]. In a "
        "sandbox, load_extension runs the install line if the program is missing. A version "
        "that fails to load leaves the loaded one in place. Call "
        "unload_extension to remove an extension you no longer need. Start "
        "the file with a one-line docstring that says what it gives you. "
        "Files left by earlier sessions stay in the directory and are not "
        "loaded; list_extensions shows each file's name, path and description.\n\n"
        '"""Count the words in a text."""\n\n'
        "from harnessed import Plugin, tool\n\n\n"
        "class WordCount(Plugin):\n"
        '    @tool(readonly=True, description="Count the words in a text.")\n'
        "    async def word_count(self, text: str) -> int:\n"
        "        return len(text.split())"
    )


def _mount_name(name: str) -> str:
    return f"extension:{name}"


def _without(records: list[ExtensionRecord], name: str) -> list[ExtensionRecord]:
    return [record for record in records if record.name != name]


def _open(sources: ExtensionSources, directory: Path) -> LoadedExtension:
    imports = ExtensionImports(sources, directory)
    try:
        plugin = imports.open()
    except BaseException as error:
        imports.close()
        if isinstance(error, ToolError) or not isinstance(error, Exception):
            raise
        summary = f"Extension {sources.name!r} could not be imported"
        raise ToolError(_failure(summary, error, sources)) from error
    return LoadedExtension(plugin, imports, sources)


def _failure(summary: str, error: Exception, sources: ExtensionSources | None = None) -> str:
    frames = [] if sources is None else sources.frames(error)
    lines = [*traceback.format_list(frames), *traceback.format_exception_only(error)]
    detail = "".join(lines).rstrip()
    return f"{summary}:\n{detail[-_MAX_FAILURE_CHARS:]}"
