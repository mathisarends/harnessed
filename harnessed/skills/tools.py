import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import override

from pydantic import BaseModel, ConfigDict

from harnessed.errors import ConfigError
from harnessed.events import ToolCallFinishedEvent, ToolCallRequestedEvent
from harnessed.hooks import PrepareRequest
from harnessed.kernel import Next, PluginScope, hook, needs
from harnessed.models import (
    AssistantMessage,
    ModelRequest,
    SystemMessage,
    ToolMessage,
    ToolStatus,
    UserMessage,
)
from harnessed.plugin import Plugin
from harnessed.sessions import SessionValue
from harnessed.sessions.hooks import SessionAppended
from harnessed.sessions.log import SessionLog
from harnessed.tools import ToolError, tool

from .files import read_resource, read_skill, skill_files
from .registry import SKILL_TOOLS, SkillCatalog
from .values import LoadedSkill, Skill, SkillDirectory, SkillEntry, SkillName


class _Loaded(BaseModel):
    model_config = ConfigDict(strict=True)
    name: SkillName
    instructions: str


class SkillTools(Plugin, slot="skill_tools", provides=SKILL_TOOLS):
    """Let the model load the instructions and resources of the session's skills.

    ``Agent`` lists it. A harness lists it next to the plugins that bring skills.
    Its tools stay declared while the catalog is empty, so runtime mounts can add
    skills without changing the tool catalog; until then they refuse each call.
    """

    _catalog = needs(SkillCatalog)
    _log = needs(SessionLog)
    # Loaded skill instructions by name, retained across compaction and restoration.
    _retained = SessionValue(dict[str, str], key="harnessed.skills.loaded", default={})

    @override
    async def setup(self, scope: PluginScope) -> None:
        self._calls: set[str] = set()
        self._loaded = self._retained.get()
        for message in self._log.messages:
            if isinstance(message, AssistantMessage):
                self._calls.update(
                    call.id for call in message.tool_calls if call.name == "load_skill"
                )
            elif isinstance(message, ToolMessage) and message.tool_call_id in self._calls:
                if message.status is ToolStatus.OK:
                    self._remember_instructions(message.text)
                self._calls.discard(message.tool_call_id)

    @hook(SessionAppended)
    async def recorded(self, event: SessionAppended) -> None:
        self._remember(event.event)
        if isinstance(event.event, ToolCallFinishedEvent) and self._loaded:
            await self._retained.set(dict(self._loaded))

    @hook(PrepareRequest)
    async def enrich(self, _event: PrepareRequest, next_: Next[ModelRequest]) -> ModelRequest:
        request = await next_()
        # Instructions of a plugin that left the session would name tools that are gone.
        active = {entry.info.name for entry in self._catalog.entries}
        retained = [
            UserMessage(f"Loaded skill {name}:\n{instructions}", id=f"skill:{name}")
            for name, instructions in self._loaded.items()
            if name in active
        ]
        if not retained:
            return request
        messages = request.messages
        # Keep retained context after the system prefix and before the conversation.
        prefix_end = next(
            (i for i, message in enumerate(messages) if not isinstance(message, SystemMessage)),
            len(messages),
        )
        return replace(
            request, messages=(*messages[:prefix_end], *retained, *messages[prefix_end:])
        )

    @tool(readonly=True, output_limit=None)
    async def load_skill(self, name: SkillName) -> LoadedSkill:
        """Load a skill's complete instructions, directory and resource file names."""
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
            # Only a directory on the filesystem has a path other tools can use.
            directory = root if isinstance(root, Path) else None
            return LoadedSkill(
                name=name, instructions=instructions, directory=directory, files=tuple(files)
            )
        except (ConfigError, OSError, ValueError) as error:
            raise ToolError(str(error)) from error

    @tool(readonly=True, output_limit=None)
    async def read_skill_file(self, name: SkillName, path: str) -> str:
        """Read a complete UTF-8 resource inside the named skill; never execute it."""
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
        if isinstance(event, ToolCallRequestedEvent):
            if event.call.name == "load_skill":
                self._calls.add(event.call.id)
            else:
                self._calls.discard(event.call.id)
        elif isinstance(event, ToolCallFinishedEvent) and event.call_id in self._calls:
            if event.result.status == ToolStatus.OK:
                self._remember_instructions(event.result.text)
            self._calls.discard(event.call_id)

    def _remember_instructions(self, text: str) -> None:
        try:
            data, _ = _JSON_DECODER.raw_decode(text.lstrip())
            loaded = _Loaded.model_validate(data)
        except (ValueError, TypeError):
            return
        self._loaded[loaded.name] = loaded.instructions

    def _entry(self, name: str) -> SkillEntry:
        entries = self._catalog.entries
        if not entries:
            raise ToolError("No skills are available in this session")
        for entry in entries:
            if entry.info.name == name:
                return entry
        raise ToolError(f"Unknown skill: {name}")


_JSON_DECODER = json.JSONDecoder()
