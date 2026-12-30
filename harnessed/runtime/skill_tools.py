import asyncio
import json
from pathlib import Path
from typing import override

from pydantic import BaseModel, ConfigDict

from harnessed.context import ContextStrategy
from harnessed.errors import ConfigError
from harnessed.events import ToolCallFinishedEvent, ToolCallRequestedEvent
from harnessed.kernel import PluginScope, hook, needs
from harnessed.models import AssistantMessage, ToolMessage, ToolStatus
from harnessed.plugin import Plugin
from harnessed.prompts import SystemPromptStore
from harnessed.sessions import SessionValue
from harnessed.sessions.hooks import SessionAppended
from harnessed.sessions.log import SessionLog
from harnessed.skills import LoadedSkill, Skill, SkillCatalog, SkillDirectory, SkillEntry
from harnessed.skills.files import read_resource, read_skill, skill_files
from harnessed.skills.values import SkillName
from harnessed.tools import ToolError, tool


class _Loaded(BaseModel):
    model_config = ConfigDict(strict=True)
    name: SkillName
    instructions: str


class SkillTools(Plugin, slot="skill_tools"):
    _catalog = needs(SkillCatalog)
    _log = needs(SessionLog)
    _prompt = needs(SystemPromptStore)
    _retained = SessionValue(dict[str, str], key="harnessed.skills.loaded", default={})

    @override
    async def setup(self, scope: PluginScope) -> None:
        self._calls: set[str] = set()
        self._results: dict[str, str] = {}
        self._loaded = self._retained.get()
        for message in self._log.messages:
            match message:
                case AssistantMessage():
                    self._calls.update(
                        call.id for call in message.tool_calls if call.name == "load_skill"
                    )
                case ToolMessage() if message.tool_call_id in self._calls:
                    if message.status is ToolStatus.OK:
                        self._remember_instructions(message.text, message.tool_call_id)
                    self._calls.discard(message.tool_call_id)
                case _:
                    pass
        self._prompt.track(self._restated, owner=scope)

    @hook(SessionAppended)
    async def recorded(self, event: SessionAppended) -> None:
        self._remember(event.event)
        if isinstance(event.event, ToolCallFinishedEvent) and self._loaded:
            await self._retained.set(dict(self._loaded))

    @tool(
        deferred=False,
        readonly=True,
        output_limit=None,
        description="Load a skill's complete instructions, directory and resource file names.",
    )
    async def load_skill(self, name: SkillName) -> LoadedSkill:
        source = self._entry(name).source
        if isinstance(source, Skill):
            return LoadedSkill(name=name, instructions=source.instructions)
        if not isinstance(source, SkillDirectory):
            instructions = await source.instructions()
            files = await source.files()
            return LoadedSkill(name=name, instructions=instructions, files=files)
        root = source.root
        try:
            _, instructions = await asyncio.to_thread(read_skill, root, body=True)
            files = await asyncio.to_thread(skill_files, root)
            assert instructions is not None
            directory = root if isinstance(root, Path) else None
            return LoadedSkill(
                name=name, instructions=instructions, directory=directory, files=tuple(files)
            )
        except (ConfigError, OSError, ValueError) as error:
            raise ToolError(str(error)) from error

    @tool(
        deferred=False,
        readonly=True,
        output_limit=None,
        description="Read a complete UTF-8 resource inside the named skill; never execute it.",
    )
    async def read_skill_file(self, name: SkillName, path: str) -> str:
        source = self._entry(name).source
        if isinstance(source, Skill):
            raise ToolError("Inline skills have no resource directory")
        if not isinstance(source, SkillDirectory):
            return await source.read_file(path)
        try:
            return await asyncio.to_thread(read_resource, source.root, path)
        except (OSError, ValueError, RuntimeError) as error:
            raise ToolError(f"Cannot read skill file: {error}") from error

    def _remember(self, event: object) -> None:
        match event:
            case ToolCallRequestedEvent():
                if event.call.name == "load_skill":
                    self._calls.add(event.call.id)
                else:
                    self._calls.discard(event.call.id)
            case ToolCallFinishedEvent() if event.call_id in self._calls:
                if event.result.status == ToolStatus.OK:
                    self._remember_instructions(event.result.text, event.call_id)
                self._calls.discard(event.call_id)
            case _:
                pass

    def _restated(self) -> dict[str, str]:
        if not self._loaded:
            return {}
        strategy = self.scope.get(ContextStrategy)
        visible: set[str] = set()
        if strategy is None or strategy.keeps_history:
            visible.update(
                message.tool_call_id
                for message in self._log.messages
                if isinstance(message, ToolMessage)
            )
        active = {entry.info.name for entry in self._catalog.entries}
        updates = self._log.instruction_updates
        restated: dict[str, str] = {}
        for name, instructions in self._loaded.items():
            source = f"skill:{name}"
            if name in active and (source in updates or self._results.get(name) not in visible):
                restated[source] = instructions
        return restated

    def _remember_instructions(self, text: str, call_id: str) -> None:
        try:
            data, _ = _JSON_DECODER.raw_decode(text.lstrip())
            loaded = _Loaded.model_validate(data)
        except (ValueError, TypeError):
            return
        self._loaded[loaded.name] = loaded.instructions
        self._results[loaded.name] = call_id

    def _entry(self, name: str) -> SkillEntry:
        entries = self._catalog.entries
        if not entries:
            raise ToolError("No skills are available in this session")
        for entry in entries:
            if entry.info.name == name:
                return entry
        raise ToolError(f"Unknown skill: {name}")


_JSON_DECODER = json.JSONDecoder()
