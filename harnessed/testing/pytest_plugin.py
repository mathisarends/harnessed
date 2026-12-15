"""Opt-in fixtures: pytest_plugins = ['harnessed.testing.pytest_plugin']."""

import pytest

from harnessed.agent import Agent
from harnessed.kernel import as_plugin_spec
from harnessed.models import Model
from harnessed.plugin import Service
from harnessed.prompts import SystemPrompt
from harnessed.prompts.instructions import PromptRenderer
from harnessed.runtime.definition import AgentDefinition, SessionOpening

from .models import ScriptedModel


@pytest.fixture
def harnessed_session():
    """Open a real session using a script and the configured public plugins."""

    def open_session(
        agent: Agent | None = None,
        *,
        script=(),
        plugins=(),
        state=None,
        instructions: str | SystemPrompt | None = None,
    ):
        model = ScriptedModel(script)
        if agent is None:
            fresh = Agent(model=model, instructions=instructions, plugins=plugins)
            return fresh.session(state=state)
        # The scripted model, given instructions and given plugins replace their slots.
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
