from collections.abc import Callable, Mapping
from dataclasses import dataclass

from pydantic import ConfigDict, TypeAdapter

from harnessed.kernel import Disposer, PluginScope, RegistrationState, Scope

from .values import PromptFormat

_TEXT_ADAPTER = TypeAdapter(str, config=ConfigDict(strict=True, hide_input_in_errors=True))


@dataclass(frozen=True, eq=False, slots=True)
class _Snapshot:
    text: str
    registration: RegistrationState
    format: PromptFormat = PromptFormat.PLAIN


type InstructionProvider = Callable[[], Mapping[str, str]]


@dataclass(frozen=True, eq=False, slots=True)
class _Section:
    provider: InstructionProvider
    registration: RegistrationState


class SystemPromptStore:
    def __init__(self, scope: Scope | PluginScope) -> None:
        self._ctx = scope
        self._snapshots: list[_Snapshot] = []
        self._sections: list[_Section] = []

    def fixed(
        self,
        text: str,
        *,
        format: PromptFormat = PromptFormat.PLAIN,
        owner: Scope | PluginScope | None = None,
    ) -> Disposer:
        owner = owner if owner is not None else Scope.current() or self._ctx
        text = _TEXT_ADAPTER.validate_python(text)
        rendering = PromptFormat(format)

        def install(registration: RegistrationState) -> Callable[[], None]:
            snapshot = _Snapshot(text, registration, rendering)
            self._snapshots.append(snapshot)
            return lambda: self._snapshots.remove(snapshot)

        return owner.register(install)

    def section(self, text: str, *, owner: Scope | PluginScope) -> Disposer:
        contribution = {owner.owner_name: _TEXT_ADAPTER.validate_python(text)}
        return self.track(lambda: contribution, owner=owner)

    def track(self, provider: InstructionProvider, *, owner: Scope | PluginScope) -> Disposer:
        def install(registration: RegistrationState) -> Callable[[], None]:
            section = _Section(provider, registration)
            self._sections.append(section)
            return lambda: self._sections.remove(section)

        return owner.register(install)

    @property
    def format(self) -> PromptFormat:
        active = self._active()
        return active.format if active is not None else PromptFormat.PLAIN

    async def render(self) -> str:
        sections = self.sections()
        return "\n\n".join(part for part in (self.base, *sections.values()) if part)

    @property
    def base(self) -> str:
        active = self._active()
        return active.text if active is not None else ""

    def sections(self) -> dict[str, str]:
        texts: dict[str, list[str]] = {}
        for section in tuple(self._sections):
            if not section.registration.active:
                continue
            for source, text in section.provider().items():
                if text:
                    texts.setdefault(source, []).append(text)
        return {source: "\n\n".join(parts) for source, parts in texts.items()}

    def _active(self) -> _Snapshot | None:
        return next(
            (snapshot for snapshot in reversed(self._snapshots) if snapshot.registration.active),
            None,
        )
