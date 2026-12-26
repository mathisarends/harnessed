from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import TYPE_CHECKING, Literal, Self, TypedDict, cast

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from harnessed.errors import ConfigError

if TYPE_CHECKING:
    from openai.types.live import (
        AudioFormatParam,
        ClientConfigParam,
        ClientDelegationParam,
        DecisionTriggerParam,
        InitialItemParam,
        MediaSessionConfigParam,
        SessionConfigParam,
        SpeechEagerness,
    )
    from openai.types.live.media_session_config_param import Audio as MediaAudio, WakePolicy

_OWNED_OPTIONS = frozenset({"model", "instructions"})
_MEDIA_OPTIONS = frozenset({"client", "idle_timeout_s", "wake_policy"})


# smelt: ignore-next[pydantic/prefer-model] -- SDK mappings contain one-shot iterables.
class VoiceOptions(TypedDict, total=False):
    audio: MediaAudio
    client: ClientConfigParam
    delegation: ClientDelegationParam
    idle_timeout_s: int
    input: tuple[InitialItemParam, ...]
    safety_identifier: str
    speech_eagerness: SpeechEagerness
    store: bool
    triggers: tuple[DecisionTriggerParam, ...]
    wake_policy: WakePolicy


class VoiceModel(StrEnum):
    GPT_LIVE_1_1 = "gpt-live-1.1"
    GPT_LIVE_1_2 = "gpt-live-1.2"


class Voice(StrEnum):
    AABHA = "aabha"
    ALLOY = "alloy"
    ASH = "ash"
    BAILIN = "bailin"
    BALLAD = "ballad"
    BEACON = "beacon"
    BOSSA = "bossa"
    BRISE = "brise"
    CALANDRIA = "calandria"
    CEDAR = "cedar"
    CINDER = "cinder"
    COMPAS = "compas"
    CORAL = "coral"
    DELTA = "delta"
    DESTELLO = "destello"
    ECHO = "echo"
    FLITZ = "flitz"
    GLEAM = "gleam"
    HALO = "halo"
    HAREMA = "harema"
    HORNERO = "hornero"
    JUNI = "juni"
    LINO = "lino"
    LUCIERNAGA = "luciernaga"
    MARIN = "marin"
    MERIDIAN = "meridian"
    NADER = "nader"
    NIRA = "nira"
    NOEUL = "noeul"
    NURI = "nuri"
    ORKUN = "orkun"
    PEARL = "pearl"
    QUARTZ = "quartz"
    RIPPLE = "ripple"
    SAGE = "sage"
    SANDEUL = "sandeul"
    SENDA = "senda"
    SHIDA = "shida"
    SHIMMER = "shimmer"
    SILLAGE = "sillage"
    STONE = "stone"
    TANYANG = "tanyang"
    TEMPO = "tempo"
    VERSE = "verse"
    VESPER = "vesper"
    WILLOW = "willow"
    YAZ = "yaz"
    YOMNA = "yomna"


class DelegationOwner(StrEnum):
    CLIENT = "client"


class _Section(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True, hide_input_in_errors=True)


class CustomVoice(_Section):
    id: str


class AudioOutput(_Section):
    voice: str | CustomVoice


class Audio(_Section):
    output: AudioOutput


class DataChannel(_Section):
    allowed_client_events: Literal["all"] | tuple[str, ...] = ()
    allowed_server_events: Literal["all"] | tuple[JsonValue, ...] = ()


class BrowserClient(_Section):
    data_channel: DataChannel = DataChannel()


class ClientDelegation(_Section):
    type: Literal[DelegationOwner.CLIENT] = DelegationOwner.CLIENT


class LiveSessionConfig(_Section):
    model: str
    audio: Audio
    instructions: str = ""
    client: BrowserClient = BrowserClient()
    delegation: ClientDelegation = ClientDelegation()

    @classmethod
    def create(cls, options: Mapping[str, object], *, model: str, voice: str) -> Self:
        owned = sorted(_OWNED_OPTIONS & options.keys())
        if owned:
            raise ConfigError(f"VoiceAgent sets these options itself: {', '.join(owned)}")
        fields = {"audio": {"output": {"voice": voice}}, **options, "model": model}
        try:
            config = cls.model_validate(fields)
        except ValidationError as error:
            raise ConfigError(f"Invalid options for the voice conversation: {error}") from error
        if "format" in config.audio.model_fields_set:
            raise ConfigError("Set the format with voice.websocket(audio_format=...)")
        return config

    def with_instructions(self, instructions: str) -> Self:
        return self.model_copy(update={"instructions": instructions})

    def media(self) -> MediaSessionConfigParam:
        return cast("MediaSessionConfigParam", self.model_dump(mode="json"))

    def primary(self, audio_format: AudioFormatParam) -> SessionConfigParam:
        invalid = sorted(self.model_fields_set & _MEDIA_OPTIONS)
        if invalid:
            raise ConfigError(f"WebRTC-only options for a primary WebSocket: {', '.join(invalid)}")
        session = self.model_dump(mode="json", exclude={"client"})
        session["audio"]["format"] = audio_format
        return cast("SessionConfigParam", session)
