# Autopilot

An `Autopilot` lets a decision model such as [Jev](https://typesafe.ai) take the
routine steps of a turn. The agent's language model, the planner, hands it a task. The
autopilot then picks one tool call per step from options you write, and gives the
step back to the planner when it is unsure or finished.

`Autopilot` is experimental. Its API, tool and stored session value may change or be
removed in any release; see the [compatibility policy](../releases.md#compatibility-policy).
Install it with a model provider for the planner:

```bash
uv add 'harnessed[openai,typesafe]'
```

Set `TYPESAFE_API_KEY` for `typesafe:` models. The questions and answers are
PydanticAI's [decision types](https://ai.pydantic.dev/models/decision/), so any
PydanticAI `DecisionModel` works in place of the model name.

## Write an autopilot

Subclass `Autopilot` with a Pydantic model for the task and implement `next_action`.
It runs before every step the autopilot takes:

```python
from typing import override

from pydantic import BaseModel, Field
from pydantic_ai.models.decision import ChoiceQuestion, NoulQuestion

from harnessed import Agent
from harnessed.experimental.autopilot import Autopilot, Done, HandOff, Options
from harnessed.models import ToolCall


class Trip(BaseModel):
    goal: str = Field(description="The goal in one sentence.")
    destination: str
    done_when: str = Field(description="A yes/no question about `page` that is yes at the goal.")


class TrainPilot(Autopilot[Trip]):
    def __init__(self, model: str, tab: Tab) -> None:
        super().__init__(model)
        self.tab = tab

    @override
    async def next_action(self, task: Trip) -> ToolCall | HandOff | Done:
        page = await self.tab.observe()
        options = Options()
        for button in page.buttons:
            options.add(f"press {button.label}", button.hint, Browser.click, ref=button.ref)
        if not options.criteria:
            return HandOff("The page has no buttons.")

        answers = await self.decide(
            state={"goal": task.goal, "page": {"heading": page.heading, "fields": page.fields}},
            questions={
                "done": NoulQuestion(instructions=task.done_when),
                "action": ChoiceQuestion(
                    instructions={
                        "question": "Which action brings `goal` closer?",
                        "focus": "Compare `page.fields` with `goal` first.",
                    },
                    criteria=options.criteria,
                ),
            },
            recent_actions=[action.result for action in self.recent(3)],
        )
        if answers.nouls["done"].noul > 0.9:
            return Done(f"Reached {page.heading}.")
        action = answers.choices["action"]
        if action.probabilities[action.choice] < 0.8:
            return HandOff(f"Unsure on {page.heading}.")
        return options[action.choice]


agent = Agent(
    model="openai:gpt-5",
    plugins=[Browser(tab), TrainPilot("typesafe:jev-latest", tab)],
)
```

`Browser` and `tab` stand for your own tool plugin and the resource it controls.

The task model becomes the parameters of a tool named `autopilot`, so its field
descriptions tell the planner what to fill in. Pass `description=` to the constructor
to say when the planner should use the tool. A subclass that overrides `setup` must
await `super().setup(scope)`.

## Control what the model sees

The decision model receives the `state` and `questions` you pass to `decide()` and
nothing else: no conversation, system prompt or tool schemas. Both reach it
unchanged, as JSON.

- `state` is a mapping or a Pydantic model. Leave out what the questions do not need.
- `instructions` and `criteria` take text or JSON. Backticked paths such as
  `` `page.fields` `` point into the state. A dotted path that the state lacks is
  logged once as a warning.
- `Options.add(name, criteria, method, **arguments)` ties an option to a call of a
  `@tool` method. The model reads the name and criteria, but not the call.
  Arguments are checked against the tool, and repeated names raise `ConfigError`.
- `recent(count)` returns the latest calls since the task began with their results,
  including the planner's.

`decide()` returns `nouls`, `choices` and `scores`, keyed by question. You choose the
thresholds, and `next_action` may ask several times or not at all. It can also return
a `ToolCall` of its own, for example for an MCP tool.

Each answered request is recorded as an `AutopilotDecisionEvent` with the exact state,
questions and answers. Read them from `result.events` to collect real situations for tests.
They contain whatever you put into the state.

## Who takes a step

| `next_action` returns | Effect |
| --- | --- |
| `ToolCall` | The call runs as a normal step with your approvals, hooks and limits. |
| `HandOff(reason)` | The planner takes one step, then the autopilot continues. |
| `Done(report)` | The planner continues alone. |

The planner also takes over without your code:

| Situation | Then |
| --- | --- |
| The last action was denied or failed, or `next_action` raises `ToolError` | Like `HandOff` |
| The same state and questions lead to the same call again | Like `HandOff` |
| The decision model is unavailable or its answer does not fit the questions | Like `Done` |
| A new message arrives during the task | The planner takes a step, then the autopilot continues |
| The step is reserved for a [final summary](sessions.md#step-progress-and-a-reserved-summary) | The planner writes it |

`recent_actions` is sent as part of the state but ignored when looking for repeats,
because it changes with every action. Put a value that shows progress, such as a wait
count, into the state if repeating a call is intended.

A task ends with its turn, and the planner ends it early by answering without a tool
call. A turn that [resumes after a crash](sessions.md#resume-after-a-crash)
continues with the autopilot. Every action counts as a step, so set `Limits(max_steps=...)` accordingly.

## What the planner sees

At each hand-over the planner reads one message with your reason and the actions
taken since its last step. It replaces their tool calls and results in the planner's
requests, which keeps them short and their prefix stable. The session keeps every
message.

Decision usage is recorded with `UsagePurpose.DECISION` and the decision model's
`ModelInfo`, and counts toward token budgets. The steps themselves cost no tokens. Their
`ModelRequestedEvent` holds the questions asked but still names the planner's model.

Run `uv run --extra typesafe python -m examples.applications.26_autopilot` for an
offline example.
