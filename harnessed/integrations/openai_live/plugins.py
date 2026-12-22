import asyncio
from collections.abc import Iterable
from contextlib import suppress
from typing import override

from harnessed.errors import SessionClosed
from harnessed.events import (
    ApprovalNeededEvent,
    AssistantMessageEvent,
    SessionStatus,
    TurnEndedEvent,
    TurnOutcome,
    UserMessageEvent,
)
from harnessed.kernel import PluginScope, hook, needs
from harnessed.models import InputOrigin, UserMessage
from harnessed.plugin import Plugin
from harnessed.sessions import SessionContext
from harnessed.sessions.hooks import SessionAppended, SessionPublished
from harnessed.sessions.inbox import SessionInbox

from .call import CallFeed
from .events import DelegationEvent, Speaker, SpeechDeltaEvent, SpeechEvent
from .line import VoiceLine
from .prompt import Announcements
from .quiet import QuietPeriod
from .requests import UnsentSpeech
from .transcript import SpeechFragment, Transcript

_UTTERANCE_QUIET_SECONDS = 1.5
_REQUEST_QUIET_SECONDS = 0.3
_REQUEST_LIMIT_SECONDS = 1.5


class CallStream(Plugin):
    def __init__(self, feed: CallFeed) -> None:
        super().__init__()
        self._feed = feed

    @hook(SessionAppended)
    def recorded(self, event: SessionAppended) -> None:
        self._feed.publish(event.event)

    @hook(SessionPublished)
    def published(self, event: SessionPublished) -> None:
        self._feed.publish(event.event)


class Transcription(Plugin):
    emits = (DelegationEvent, SpeechDeltaEvent, SpeechEvent)
    session = needs(SessionContext)

    def __init__(self, transcript: Transcript) -> None:
        super().__init__()
        self._transcript = transcript
        self._quiet = {speaker: QuietPeriod(_UTTERANCE_QUIET_SECONDS) for speaker in Speaker}

    async def run(self) -> None:
        async with asyncio.TaskGroup() as tasks:
            for speaker in Speaker:
                tasks.create_task(self._finish_when_quiet(speaker))

    async def hear(self, fragment: SpeechFragment) -> None:
        self._quiet[fragment.speaker].restart()
        await self._emit(self._transcript.add(fragment))

    async def finish(self) -> None:
        for speaker in Speaker:
            await self._emit(self._transcript.finish(speaker))

    async def _finish_when_quiet(self, speaker: Speaker) -> None:
        while True:
            await self._quiet[speaker].wait()
            await self._emit(self._transcript.finish(speaker))

    async def _emit(self, events: Iterable[SpeechEvent | SpeechDeltaEvent]) -> None:
        for event in events:
            await self.session.emit(event)


class SpokenRequests(Plugin):
    session = needs(SessionContext)
    inbox = needs(SessionInbox)

    def __init__(
        self,
        line: VoiceLine,
        transcript: Transcript,
        *,
        answer_instructions: str,
        announcements: Announcements,
    ) -> None:
        super().__init__()
        self._line = line
        self._transcript = transcript
        self._answer_instructions = answer_instructions
        self._announcements = announcements
        self._unsent = UnsentSpeech()
        self._quiet = QuietPeriod(_REQUEST_QUIET_SECONDS, limit_seconds=_REQUEST_LIMIT_SECONDS)
        self._delegation: DelegationEvent | None = None

    @override
    def instructions(self) -> str:
        return self._answer_instructions

    @override
    async def teardown(self, scope: PluginScope) -> None:
        dialogue = self._unsent.dialogue
        if not dialogue:
            return
        with suppress(SessionClosed):
            if self.session.status is SessionStatus.IDLE:
                await self.session.append_message(_context(dialogue))
            else:
                self.session.observe(_context(dialogue), source="voice_call")

    async def run(self) -> None:
        while True:
            await self._quiet.wait()
            if self._delegation is not None:
                await self._submit(self._delegation.delegation_id)

    @hook(DelegationEvent)
    def delegated(self, event: DelegationEvent) -> None:
        self._delegation = event
        self._quiet.restart()

    @hook(SpeechDeltaEvent)
    def heard(self, event: SpeechDeltaEvent) -> None:
        self._unsent.add(SpeechFragment(event.speaker, event.text, event.start_ms, event.end_ms))
        if event.speaker is Speaker.CALLER and self._extends_request(event):
            self._quiet.restart()

    def _extends_request(self, event: SpeechDeltaEvent) -> bool:
        if self._delegation is None:
            return False
        return self._quiet.active or event.start_ms < self._delegation.offset_ms

    async def _submit(self, delegation_id: str) -> None:
        request = self._unsent.take()
        if request is None:
            if self.session.status is SessionStatus.IDLE:
                self._line.speak(self._announcements.not_heard, delegation_id=delegation_id)
            return
        for utterance in self._transcript.finish(Speaker.CALLER):
            await self.session.emit(utterance)
        message = UserMessage(request.text, origin=InputOrigin.USER)
        self._line.expect(message.id, delegation_id=delegation_id)
        if request.dialogue is not None:
            self.session.observe(_context(request.dialogue), source=f"voice_call:{message.id}")
        await self.inbox.steer(message)


class SpokenReplies(Plugin):
    def __init__(self, line: VoiceLine, announcements: Announcements) -> None:
        super().__init__()
        self._line = line
        self._announcements = announcements
        self._delegation_id: str | None = None

    @hook(UserMessageEvent)
    def started(self, event: UserMessageEvent) -> None:
        self._delegation_id = self._line.claim(event.message.id, default=self._delegation_id)

    @hook(AssistantMessageEvent)
    def answered(self, event: AssistantMessageEvent) -> None:
        text = event.message.answer_text
        if event.interrupted:
            return
        if event.message.tool_calls:
            self._line.inform(text, delegation_id=self._delegation_id)
        else:
            self._line.speak(text, delegation_id=self._delegation_id)

    @hook(ApprovalNeededEvent)
    def waiting(self, event: ApprovalNeededEvent) -> None:
        text = self._announcements.for_approval(event.call)
        self._line.speak(text, delegation_id=self._delegation_id)

    @hook(TurnEndedEvent)
    def ended(self, event: TurnEndedEvent) -> None:
        if event.reason is not TurnOutcome.COMPLETED:
            self._line.speak(self._announcements.unfinished, delegation_id=self._delegation_id)
        self._delegation_id = None


def _context(dialogue: str) -> UserMessage:
    return UserMessage(f"Call transcript:\n{dialogue}")
