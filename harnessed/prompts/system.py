from collections.abc import Callable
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


class SystemPromptStore:
    def __init__(self, scope: Scope | PluginScope) -> None:
        self._ctx = scope
        self._snapshots: list[_Snapshot] = []
        self._sections: list[_Snapshot] = []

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
        text = _TEXT_ADAPTER.validate_python(text)

        def install(registration: RegistrationState) -> Callable[[], None]:
            section = _Snapshot(text, registration)
            self._sections.append(section)
            return lambda: self._sections.remove(section)

        return owner.register(install)

    @property
    def format(self) -> PromptFormat:
        active = self._active()
        return active.format if active is not None else PromptFormat.PLAIN

    async def render(self) -> str:
        active = self._active()
        parts = [] if active is None else [active.text]
        parts.extend(section.text for section in self._sections if section.registration.active)
        return "\n\n".join(part for part in parts if part)

    def _active(self) -> _Snapshot | None:
        return next(
            (snapshot for snapshot in reversed(self._snapshots) if snapshot.registration.active),
            None,
        )
