from collections.abc import Callable, Iterable
from contextlib import AbstractAsyncContextManager

import pytest

from harnessed import Session
from harnessed.agent import Agent
from harnessed.kernel import as_plugin_spec
from harnessed.models import Model, ModelChunk, ModelResponse
from harnessed.plugin import Plugin, Service
from harnessed.prompts import SystemPrompt
from harnessed.prompts.instructions import PromptRenderer
from harnessed.runtime.definition import AgentDefinition, SessionOpening
from harnessed.sessions import SessionState

from .models import ScriptedModel


@pytest.fixture
def harnessed_session() -> Callable[..., AbstractAsyncContextManager[Session]]:
    def open_session(
        agent: Agent | None = None,
        *,
        script: Iterable[str | ModelResponse | Iterable[ModelChunk]] = (),
        plugins: Iterable[Plugin] = (),
        state: SessionState | None = None,
        instructions: str | SystemPrompt | None = None,
    ) -> AbstractAsyncContextManager[Session]:
        model = ScriptedModel(script)
        if agent is None:
            fresh = Agent(model=model, instructions=instructions, plugins=plugins)
            return fresh.session(state=state)
        replacements = [Service(Model, model), *plugins]
        if instructions is not None:
            replacements.append(PromptRenderer(instructions))
        replaced = {
            slot for value in replacements if (slot := as_plugin_spec(value).slot) is not None
        }
        configured = tuple(
            value for value in agent.plugins if as_plugin_spec(value).slot not in replaced
        )
        definition = AgentDefinition(
            (*configured, *replacements), plugin_validation=agent.plugin_validation
        )
        return definition.session(SessionOpening(state=state))

    return open_session
