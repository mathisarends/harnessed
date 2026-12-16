from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Annotated, Protocol

from pydantic import Field

import harnessed.events as event_types
from harnessed.context import TokenCounter
from harnessed.context.budget import truncate
from harnessed.events import SpillExpirationReason
from harnessed.hooks import ReviewToolResult
from harnessed.kernel import Next, PluginScope, Priority, hook, needs
from harnessed.models import ToolResult
from harnessed.models.messages import SpillRef
from harnessed.plugin import Plugin, PluginConfig
from harnessed.prompts import Instructions
from harnessed.sessions.files import FileOffset, ReadLimit, SessionFiles
from harnessed.sessions.hooks import SessionAppended
from harnessed.sessions.log import SessionLog
from harnessed.tools import ToolError, tool

logger = logging.getLogger(__name__)


class SpillStore(Protocol):
    async def put(self, content: str) -> SpillRef:
        """Store full result text and return the reference used by durable spill records."""
        ...

    async def read(self, path: str, *, offset: int = 0, limit: int = 4000) -> str:
        """Read a character range from a stored result using character offsets and limits."""
        ...


class SpillCapacityExceeded(ValueError):
    """One result exceeds the session's configured spill capacity."""


class _SessionSpills:
    def __init__(self, files: SessionFiles, session: SessionLog, config: SpillConfig) -> None:
        self.files = files
        self.session = session
        self.config = config
        self._operation = asyncio.Lock()
        self._active: dict[str, SpillRef] = {}

    def apply(self, event: event_types.Spill.CreatedEvent | event_types.Spill.ExpiredEvent) -> None:
        if isinstance(event, event_types.Spill.ExpiredEvent):
            self._active.pop(event.ref.path, None)
        elif event.ref.path.startswith("spills/"):
            self._active[event.ref.path] = event.ref

    async def restore(self) -> None:
        self._active = {
            ref.path: ref for ref in self.session.resources if ref.path.startswith("spills/")
        }
        await self._make_room(0, extra_files=0)

    async def _expire(
        self, key: str, *, reason: SpillExpirationReason = SpillExpirationReason.RETENTION
    ) -> None:
        ref = self._active.pop(key, None)
        if ref is not None:
            event = event_types.Spill.ExpiredEvent(ref, reason)
            try:
                await self.session.append(event)
            except BaseException:
                if self.session.last(event_types.Spill.ExpiredEvent) is not event:
                    self._active[key] = ref
                raise
        await self.files.remove(key)

    async def put(self, content: str) -> SpillRef:
        if len(content) > self.config.max_bytes:
            raise SpillCapacityExceeded("Tool output exceeds the session spill budget")
        data = content.encode("utf-8")
        if len(data) > self.config.max_bytes:
            raise SpillCapacityExceeded("Tool output exceeds the session spill budget")
        digest = hashlib.sha256(data).hexdigest()
        ref = SpillRef(f"spills/{digest}.txt", digest)
        async with self._operation:
            await self._make_room(len(data), exclude=ref.path)
            # A cancelled new write is an orphan until its ref enters the log.
            # Reusing an existing digest never invalidates that older reference.
            await self.files.put(ref.path, content)
            self._active[ref.path] = ref
        return ref

    async def read(self, path: str, *, offset: int = 0, limit: int = 4000) -> str:
        if path not in self._active:
            raise ToolError(
                "Stored tool output is expired or does not belong to this session. "
                "Use smaller source ranges."
            )
        try:
            return await self.files.read(path, offset=offset, limit=limit)
        except FileNotFoundError:
            await self._expire(path, reason=SpillExpirationReason.MISSING)
            raise ToolError(
                "Stored tool output is unavailable. Rerun the source with smaller ranges."
            ) from None

    async def _make_room(self, size: int, *, extra_files: int = 1, exclude: str = "") -> None:
        entries = sorted(
            (
                entry
                for entry in await self.files.entries()
                if entry.key.startswith("spills/") and entry.key != exclude
            ),
            key=lambda entry: (entry.modified_ns, entry.key),
        )
        total = sum(entry.size_bytes for entry in entries)
        count = len(entries)
        for entry in entries:
            if (
                total + size <= self.config.max_bytes
                and count + extra_files <= self.config.max_files
            ):
                break
            await self._expire(entry.key)
            count -= 1
            total -= entry.size_bytes


class SpillConfig(PluginConfig):
    threshold_tokens: Annotated[int, Field(ge=1)] = 8000
    preview_tokens: Annotated[int, Field(ge=0)] = 256
    max_files: Annotated[int, Field(ge=1)] = 128
    max_bytes: Annotated[int, Field(ge=1)] = 32 * 1024 * 1024


_SPILL_INSTRUCTIONS = Instructions(
    text=(
        "Use read_tool_output with the path from a preview and an offset and limit in characters."
    )
)


class ToolOutputPreview(Plugin[SpillConfig], slot="spill"):
    """Show a preview of large text results and keep the full text available by range."""

    emits = (event_types.Spill.CreatedEvent, event_types.Spill.ExpiredEvent)
    if TYPE_CHECKING:
        SpillCreatedEvent = event_types.Spill.CreatedEvent
        SpillExpiredEvent = event_types.Spill.ExpiredEvent

    counter = needs(TokenCounter)
    session = needs(SessionLog)
    files = needs(SessionFiles)

    def __init__(
        self,
        *,
        threshold_tokens: int = 8000,
        preview_tokens: int = 256,
        max_files: int = 128,
        max_bytes: int = 32 * 1024 * 1024,
    ) -> None:
        super().__init__(
            config=SpillConfig(
                threshold_tokens=threshold_tokens,
                preview_tokens=preview_tokens,
                max_files=max_files,
                max_bytes=max_bytes,
            )
        )

    def instructions(self) -> Instructions:
        return _SPILL_INSTRUCTIONS

    async def setup(self, scope: PluginScope) -> None:
        self.store = _SessionSpills(self.files, self.session, self.config)
        await self.store.restore()
        scope.provide(SpillStore, self.store)

    @hook(SessionAppended, priority=Priority.GUARD)
    def recorded(self, event: SessionAppended) -> None:
        if isinstance(event.event, event_types.Spill.CreatedEvent | event_types.Spill.ExpiredEvent):
            self.store.apply(event.event)

    @hook(ReviewToolResult, priority=Priority.OBSERVE)
    async def spill(
        self,
        event: ReviewToolResult,
        next_: Next[ToolResult],
    ) -> ToolResult:
        result = await next_()
        if event.output_limit is None:
            return result
        tokens = self.counter.count_text(result.text)
        if (
            tokens <= self.config.threshold_tokens
            or result.spill is not None
            or event.call.name == "read_tool_output"
        ):
            return result
        try:
            ref = await self.store.put(result.text)
        except SpillCapacityExceeded:
            return result.with_note("Storage budget exceeded.")
        except OSError:
            logger.exception("Session spill write failed")
            return result.with_note("Tool output storage unavailable.")
        await self.session.append(event_types.Spill.CreatedEvent(event.call.id, ref, tokens))
        preview = truncate(
            result.text, min(self.config.preview_tokens, self.config.threshold_tokens), self.counter
        )
        text = (
            f"Tool output stored at {ref.path} ({tokens} estimated tokens; sha256={ref.sha256}).\n"
            f"Preview:\n{preview}\n\n"
            "Use read_tool_output(path=..., offset=0, limit=4000) for character ranges."
        )
        return replace(result.with_text(text), spill=ref)

    @tool(
        readonly=True,
        parallel=True,
        resources=("session-spills",),
        output_limit=None,
        description="Read stored tool output by Unicode character range, up to 16000 characters.",
    )
    async def read_tool_output(
        self, path: str, offset: FileOffset = 0, limit: ReadLimit = 4000
    ) -> str:
        return await self.store.read(path, offset=offset, limit=limit)
