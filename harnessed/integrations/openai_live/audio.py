from __future__ import annotations

from base64 import b64decode, b64encode
from binascii import Error as Base64Error

from pydantic import TypeAdapter, ValidationError

from harnessed.errors import ConfigError, ProviderError

try:
    from openai.types.live import AudioFormatParam
except ModuleNotFoundError as error:
    if error.name != "openai":
        raise

_G711_RATE_HZ = 8000


def select_format(audio_format: AudioFormatParam | None) -> AudioFormatParam:
    if audio_format is None:
        return {"type": "audio/pcm", "rate": 24000}
    try:
        adapter = TypeAdapter(AudioFormatParam)
        selected = adapter.validate_python(audio_format, strict=True)
    except ValidationError as error:
        raise ConfigError("Invalid Live WebSocket audio format") from error
    if selected["type"] != "audio/pcm" and selected["rate"] != _G711_RATE_HZ:
        raise ConfigError("G.711 audio requires a sample rate of 8000 Hz")
    return selected


def encode_audio(chunk: bytes, *, pcm: bool) -> str:
    if not chunk:
        raise ConfigError("An input audio chunk cannot be empty")
    if pcm and len(chunk) % 2:
        raise ConfigError("PCM16 input must contain whole two-byte samples")
    return b64encode(chunk).decode("ascii")


def decode_audio(delta: str) -> bytes:
    try:
        return b64decode(delta, validate=True)
    except (Base64Error, ValueError, TypeError) as error:
        raise ProviderError("Invalid base64 in Live output audio") from error
