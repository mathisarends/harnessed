from __future__ import annotations

from typing import TYPE_CHECKING

from harnessed.errors import ConfigError
from harnessed.models import ModelInfo, RealtimeListener

from .link import RealtimeLink

if TYPE_CHECKING:
    from pydantic_ai.realtime import RealtimeModel as NativeRealtimeModel
    from pydantic_ai.realtime import RealtimeModelSettings


class PydanticAIRealtime:
    """A PydanticAI realtime model, which each session reaches through its own link.

    Strings name the model as PydanticAI does, such as
    ``"openai:gpt-realtime-2.1"``. ``settings`` are PydanticAI realtime settings,
    including provider-specific ones such as ``{"openai_voice": "marin"}``.
    """

    def __init__(
        self,
        model: str | NativeRealtimeModel,
        *,
        settings: RealtimeModelSettings | None = None,
    ) -> None:
        self._native = _resolve(model)
        self._settings = settings
        self.info = ModelInfo(
            self._native.model_name,
            provider=self._native.system,
            context_window=self._native.context_window,
        )

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.info.provider}:{self.info.name})"

    @property
    def input_sample_rate(self) -> int:
        return self._native.audio_input_sample_rate

    @property
    def output_sample_rate(self) -> int:
        return self._native.audio_output_sample_rate

    def connect(self, listener: RealtimeListener) -> RealtimeLink:
        """Create one session's link; it connects when first used."""
        return RealtimeLink(
            self._native, listener=listener, info=self.info, settings=self._settings
        )


def _resolve(model: str | NativeRealtimeModel) -> NativeRealtimeModel:
    try:
        from pydantic_ai.realtime import RealtimeModel, infer_realtime_model
    except ImportError as exc:
        raise ConfigError(_INSTALL) from exc
    if isinstance(model, RealtimeModel):
        return model
    try:
        return infer_realtime_model(model)
    except ImportError as exc:
        raise ConfigError(_INSTALL) from exc
    except Exception as exc:
        # Provider construction can fail in arbitrary SDK or application code.
        raise ConfigError(f"Unable to configure realtime model: {exc}") from exc


_INSTALL = "Install the realtime extra: uv add 'harnessed[realtime]'"
