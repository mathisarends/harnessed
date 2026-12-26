import asyncio
from base64 import b64decode
from enum import StrEnum
from io import BytesIO
from struct import error as StructError
from typing import Literal, NamedTuple, Self
from zlib import error as ZlibError

from pydantic import BaseModel, ConfigDict, Field

from harnessed.errors import ExtraNotInstalled, ProviderError
from harnessed.kernel import run_sync
from harnessed.models import ImagePart

from .events import DelegationEvent

try:
    from PIL import Image
except ModuleNotFoundError as error:
    if error.name != "PIL":
        raise
    Image = None

_VIDEO_TIMEOUT_SECONDS = 3.0
_BUFFER_LIMIT_BYTES = 16 * 1024 * 1024
_CHUNK_LIMIT = 4096
_FRAME_PIXEL_LIMIT = 32 * 1024 * 1024
_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG"}
_PNG_END = b"\x00\x00\x00\x00IEND\xae\x42\x60\x82"


class LiveEventType(StrEnum):
    VIDEO_DELTA = "session.delegation.video.delta"


class DelegationVideoDeltaEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="allow", strict=True, hide_input_in_errors=True)

    type: Literal[LiveEventType.VIDEO_DELTA] = LiveEventType.VIDEO_DELTA
    event_id: str
    client_event_id: str | None = None
    delegation_id: str
    frame_index: int
    chunk_index: int
    chunk_count: int
    offset_ms: int
    mime_type: str
    delta: str = Field(repr=False)


class DelegatedMedia(BaseModel):
    model_config = ConfigDict(from_attributes=True, strict=True, hide_input_in_errors=True)

    video_frame_count: int = Field(default=0, ge=0)


class VideoBuffer:
    def __init__(self) -> None:
        self._active: dict[str, _Frames] = {}
        self._size = 0

    def begin(self, event: DelegationEvent) -> None:
        if event.video_frame_count:
            self._active[event.delegation_id] = _Frames(event.video_frame_count)

    def append(self, chunk: DelegationVideoDeltaEvent) -> None:
        frames = self._active.get(chunk.delegation_id)
        if frames is None or frames.invalid or asyncio.get_running_loop().time() > frames.deadline:
            return
        try:
            self._size += frames.add(chunk, remaining=_BUFFER_LIMIT_BYTES - self._size)
        except ProviderError:
            frames.invalid = True
            frames.ready.set()

    async def take(self, delegation_id: str) -> tuple[ImagePart, ...] | None:
        frames = self._active.get(delegation_id)
        if frames is None:
            return ()
        try:
            async with asyncio.timeout_at(frames.deadline):
                await frames.ready.wait()
        except TimeoutError:
            return None
        finally:
            del self._active[delegation_id]
            self._size -= frames.size
        if frames.invalid:
            return None
        try:
            return await run_sync(frames.images)
        except (ValueError, ProviderError):
            return None


class _Frames:
    def __init__(self, count: int) -> None:
        self.deadline = asyncio.get_running_loop().time() + _VIDEO_TIMEOUT_SECONDS
        self.ready = asyncio.Event()
        self.invalid = False
        self.size = 0
        self._count = count
        self._frames: dict[int, _Frame] = {}
        self._complete = 0

    def add(self, chunk: DelegationVideoDeltaEvent, *, remaining: int) -> int:
        if not 0 <= chunk.frame_index < self._count:
            raise ProviderError("Invalid frame index")
        frame = self._frames.get(chunk.frame_index)
        if frame is None:
            frame = _Frame(chunk)
            self._frames[chunk.frame_index] = frame
        added = frame.add(chunk, remaining=remaining)
        self.size += added
        if added and frame.complete:
            self._complete += 1
            if self._complete == self._count:
                self.ready.set()
        return added

    def images(self) -> tuple[ImagePart, ...]:
        return tuple(self._frames[index].image() for index in range(self._count))


class _Metadata(NamedTuple):
    mime_type: str
    offset_ms: int
    chunk_count: int

    @classmethod
    def read(cls, chunk: DelegationVideoDeltaEvent) -> Self:
        if chunk.mime_type not in _FORMATS:
            raise ProviderError("Unexpected frame media type")
        if not 0 < chunk.chunk_count <= _CHUNK_LIMIT:
            raise ProviderError("Invalid chunk count")
        return cls(chunk.mime_type, chunk.offset_ms, chunk.chunk_count)


class _Frame:
    def __init__(self, chunk: DelegationVideoDeltaEvent) -> None:
        self._metadata = _Metadata.read(chunk)
        self._parts: dict[int, str] = {}

    @property
    def complete(self) -> bool:
        return len(self._parts) == self._metadata.chunk_count

    def add(self, chunk: DelegationVideoDeltaEvent, *, remaining: int) -> int:
        if _Metadata.read(chunk) != self._metadata:
            raise ProviderError("Frame metadata changed")
        if not 0 <= chunk.chunk_index < chunk.chunk_count:
            raise ProviderError("Invalid chunk index")
        if chunk.chunk_index in self._parts:
            if self._parts[chunk.chunk_index] != chunk.delta:
                raise ProviderError("Conflicting frame chunks")
            return 0
        if not chunk.delta.isascii() or not 0 < len(chunk.delta) <= remaining:
            raise ProviderError("Invalid frame chunk size or encoding")
        self._parts[chunk.chunk_index] = chunk.delta
        return len(chunk.delta)

    def image(self) -> ImagePart:
        encoded = "".join(self._parts[index] for index in range(self._metadata.chunk_count))
        data = b64decode(encoded, validate=True)
        _validate_image(data, _FORMATS[self._metadata.mime_type])
        return ImagePart(f"data:{self._metadata.mime_type};base64,{encoded}")


def _validate_image(data: bytes, image_format: str) -> None:
    if Image is None:
        raise ExtraNotInstalled(
            "Install the openai-live extra with: uv add 'harnessed[openai-live]'"
        )
    if image_format == "PNG" and not data.endswith(_PNG_END):
        raise ProviderError("Missing or incomplete PNG end chunk")
    try:
        with Image.open(BytesIO(data), formats=(image_format,)) as image:
            if image.width * image.height > _FRAME_PIXEL_LIMIT:
                raise ProviderError("Delegated camera frame exceeds the pixel limit")
            image.verify()
        with Image.open(BytesIO(data), formats=(image_format,)) as image:
            image.load()
    except (
        OSError,
        SyntaxError,
        EOFError,
        StructError,
        ZlibError,
        Image.DecompressionBombError,
    ) as error:
        raise ProviderError("Invalid delegated camera frame") from error
