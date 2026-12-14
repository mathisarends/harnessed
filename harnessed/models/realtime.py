from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from typing import Protocol

from .messages import UserMessage
from .model import ModelInfo, ModelRequest, ModelResponse


class RealtimeListener(Protocol):
    """Notifications from outside the turn driver, in arrival order."""

    @property
    def play_unsolicited_audio(self) -> bool:
        """Allow a spontaneous reply once its transcript is admitted by respond().

        When false, play only replies to explicit requests, even during microphone input.
        """
        ...

    async def heard(self, message: UserMessage) -> None:
        """Queue a final transcript once, retaining its identity for correlation."""
        ...

    async def speech_started(self) -> None:
        """Tell the application that playback may need to stop."""
        ...

    async def cancelled(self, call_ids: tuple[str, ...]) -> None:
        """Withdraw a pending tool batch by provider call ID."""
        ...


class RealtimeConnection(Protocol):
    """A session's duplex channel. The audio path stays live during tool execution."""

    @property
    def connected(self) -> bool:
        """Whether the channel already holds a live provider session."""
        ...

    async def open(self, seed: ModelRequest) -> None:
        """Seed a conversation before the first microphone input."""
        ...

    async def respond(self, request: ModelRequest) -> ModelResponse:
        """Deliver new input and yield a final answer or an actionable tool batch.

        A spoken message is already at the provider. Match its ID instead of
        resending the transcript. A subsequent request carries reviewed results.
        """
        ...

    async def send_audio(self, chunk: bytes) -> None:
        """Send mono PCM16 samples at the input rate."""
        ...

    def audio(self) -> AsyncIterator[bytes]:
        """Read mono PCM16 output independently of the turn driver."""
        ...

    async def interrupt(self, *, played_ms: int | None = None) -> None:
        """Stop speech, optionally truncating it at the playback position."""
        ...

    async def reset(self) -> None:
        """Forget an incomplete provider exchange before the next turn."""
        ...


class RealtimeModel(Protocol):
    """A reusable configuration that creates an independent channel per activation."""

    @property
    def info(self) -> ModelInfo:
        """Identify the source of the session's recorded exchanges."""
        ...

    @property
    def input_sample_rate(self) -> int:
        """Microphone sample rate in Hz."""
        ...

    @property
    def output_sample_rate(self) -> int:
        """Playback sample rate in Hz."""
        ...

    def connect(
        self, listener: RealtimeListener
    ) -> AbstractAsyncContextManager[RealtimeConnection]:
        """Own one session's channel until the loop unmounts."""
        ...
