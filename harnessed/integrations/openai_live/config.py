from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from harnessed.errors import ConfigError

_OWNED_OPTIONS = frozenset({"model", "instructions"})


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


class CallConfig(_Section):
    model: str
    instructions: str
    audio: Audio
    client: BrowserClient = BrowserClient()
    delegation: ClientDelegation = ClientDelegation()

    @classmethod
    def create(
        cls, options: Mapping[str, Any], *, model: str, voice: str, instructions: str
    ) -> Self:
        owned = sorted(_OWNED_OPTIONS & options.keys())
        if owned:
            raise ConfigError(f"VoiceAgent sets these options itself: {', '.join(owned)}")
        fields = {
            "audio": {"output": {"voice": voice}},
            **options,
            "model": model,
            "instructions": instructions,
        }
        try:
            return cls.model_validate(fields)
        except ValidationError as error:
            raise ConfigError(f"Invalid options for the voice call: {error}") from error

    def with_instructions(self, instructions: str) -> Self:
        return self.model_copy(update={"instructions": instructions})
