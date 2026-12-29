import asyncio
from collections.abc import Iterable
from contextlib import suppress
from typing import override

from harnessed.errors import SessionClosed
from harnessed.events import (
    ApprovalNeededEvent,
    AssistantMessageEvent,
    InboxAddedEvent,
    SessionStatus,
    ToolCallFinishedEvent,
    ToolCallRequestedEvent,
    ToolProgressEvent,
    TurnEndedEvent,
    TurnOutcome,
    UserMessageEvent,
)
from harnessed.kernel import PluginScope, hook, needs
from harnessed.models import TextPurpose, UserMessage
from harnessed.plugin import Plugin
from harnessed.sessions import SessionContext
from harnessed.sessions.hooks import SessionAppended, SessionPublished
from harnessed.sessions.inbox import SessionInbox

from .delegations import PendingDelegations
from .events import (
    DelegationEvent,
    Speaker,
    SpeechDeltaEvent,
    SpeechEvent,
    VoiceDeliveryFailedEvent,
)
from .outbox import VoiceOutbox
from .prompt import Announcements
from .quiet import QuietPeriod
from .replay import SubmittedRequests
from .requests import RequestBuffer, SpokenRequest
from .stream import EventFeed
from .transcript import ReceivedSpeech, SpeechFragment, Transcript
from .video import DelegationVideoDeltaEvent

_UTTERANCE_QUIET_SECONDS = 1.5


class EventRelay(Plugin):
    def __init__(self, feed: EventFeed) -> None:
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
        outbox: VoiceOutbox,
        delegations: PendingDelegations,
        transcript: Transcript,
        *,
        answer_instructions: str,
        announcements: Announcements,
    ) -> None:
        super().__init__()
        self._outbox = outbox
        self._delegations = delegations
        self._transcript = transcript
        self._answer_instructions = answer_instructions
        self._announcements = announcements
        self._requests = RequestBuffer()

    @override
    def instructions(self) -> str:
        return self._answer_instructions

    @override
    async def teardown(self, scope: PluginScope) -> None:
        dialogue = self._requests.finish_dialogue()
        if not dialogue:
            return
        with suppress(SessionClosed):
            if self.session.status is SessionStatus.IDLE:
                await self.session.append_message(_context(dialogue))
            else:
                self.session.observe(_context(dialogue), source="voice")

    async def run(self, submitted: SubmittedRequests) -> None:
        while True:
            request = await self._requests.next()
            if not submitted.contains(request.delegation_id):
                await self._submit(request, submitted)

    @hook(DelegationEvent)
    def delegated(self, event: DelegationEvent) -> None:
        self._requests.delegate(event)

    def hear(self, speech: ReceivedSpeech) -> None:
        self._requests.hear(speech)

    def video(self, chunk: DelegationVideoDeltaEvent) -> None:
        self._requests.video(chunk)

    async def _submit(self, request: SpokenRequest, submitted: SubmittedRequests) -> None:
        delegation_id = request.delegation_id
        message = request.message
        if message is None:
            if request.missing_video:
                self._outbox.speak(
                    self._announcements.video_unavailable, delegation_id=delegation_id
                )
            elif self.session.status is SessionStatus.IDLE:
                self._outbox.speak(self._announcements.not_heard, delegation_id=delegation_id)
            return
        for utterance in self._transcript.finish(Speaker.USER):
            await self.session.emit(utterance)
        self._delegations.expect(message.id, delegation_id=delegation_id)
        if request.dialogue is not None:
            self.session.observe(_context(request.dialogue), source=f"voice:{message.id}")
        accepted = False
        try:
            await self.inbox.steer(message)
            accepted = True
        finally:
            if accepted or self._inbox_recorded(message.id):
                submitted.remember(delegation_id, request.event_ids)

    def _inbox_recorded(self, message_id: str) -> bool:
        return any(
            isinstance(event, InboxAddedEvent) and event.message.id == message_id
            for event in self.session.log.events
        )


class SpokenReplies(Plugin):
    emits = (VoiceDeliveryFailedEvent,)

    def __init__(
        self, outbox: VoiceOutbox, delegations: PendingDelegations, announcements: Announcements
    ) -> None:
        super().__init__()
        self._outbox = outbox
        self._delegations = delegations
        self._announcements = announcements
        self._delegation_id: str | None = None
        self._calls: dict[str, str] = {}

    @hook(UserMessageEvent)
    def started(self, event: UserMessageEvent) -> None:
        self._delegation_id = self._delegations.claim(event.message.id, default=self._delegation_id)

    @hook(AssistantMessageEvent)
    def answered(self, event: AssistantMessageEvent) -> None:
        if event.interrupted:
            return
        message = event.message
        if message.tool_calls:
            self._outbox.inform(message.text, delegation_id=self._delegation_id)
            return
        if not isinstance(message.content, str):
            for part in message.content:
                if part.ref.purpose is TextPurpose.PROGRESS:
                    self._outbox.inform(part.text, delegation_id=self._delegation_id)
        self._outbox.speak(message.answer_text, delegation_id=self._delegation_id)

    @hook(ToolCallRequestedEvent)
    def requested(self, event: ToolCallRequestedEvent) -> None:
        owner = self._delegation_id
        if event.parent_call_id is not None:
            owner = self._calls.get(event.parent_call_id)
        if owner is not None:
            self._calls[event.call.id] = owner

    @hook(ToolProgressEvent)
    def progress(self, event: ToolProgressEvent) -> None:
        if (owner := self._calls.get(event.call_id)) is not None:
            self._outbox.inform(event.text, delegation_id=owner)

    @hook(ToolCallFinishedEvent)
    def finished(self, event: ToolCallFinishedEvent) -> None:
        self._calls.pop(event.call_id, None)

    @hook(ApprovalNeededEvent)
    def waiting(self, event: ApprovalNeededEvent) -> None:
        text = self._announcements.for_approval(event.call)
        owner = self._calls.get(event.call.id, self._delegation_id)
        self._outbox.speak(text, delegation_id=owner)

    @hook(TurnEndedEvent)
    def ended(self, event: TurnEndedEvent) -> None:
        if event.reason is not TurnOutcome.COMPLETED:
            self._outbox.speak(self._announcements.unfinished, delegation_id=self._delegation_id)
        self._calls.clear()
        self._delegation_id = None


def _context(dialogue: str) -> UserMessage:
    return UserMessage(f"Voice transcript:\n{dialogue}")
