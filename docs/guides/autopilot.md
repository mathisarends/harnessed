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


class Sorting(BaseModel):
    rule: str = Field(description="How to sort the inbox, in one sentence.")


class MailSorter(Autopilot[Sorting]):
    def __init__(self, model: str, inbox: Inbox) -> None:
        super().__init__(model)
        self.inbox = inbox

    @override
    async def next_action(self, task: Sorting) -> ToolCall | HandOff | Done:
        mail = await self.inbox.oldest()
        if mail is None:
            return Done("The inbox is empty.")
        options = Options()
        for folder in self.inbox.folders:
            options.add(
                folder.name, folder.description, Mails.move, mail_id=mail.id, folder=folder.name
            )

        answers = await self.decide(
            state={"rule": task.rule, "mail": {"subject": mail.subject, "text": mail.text}},
            questions={
                "urgent": NoulQuestion(instructions="Does `mail.text` need an answer today?"),
                "folder": ChoiceQuestion(
                    instructions={
                        "question": "Which folder fits `mail`?",
                        "focus": "Apply `rule` before anything else.",
                    },
                    criteria=options.criteria,
                ),
            },
        )
        if answers.nouls["urgent"].noul > 0.5:
            return HandOff(f"Mail {mail.id} needs an answer: {mail.subject}")
        folder = answers.choices["folder"]
        if folder.probabilities[folder.choice] < 0.8:
            return HandOff(f"No folder clearly fits mail {mail.id}.")
        return options[folder.choice]


agent = Agent(
    model="openai:gpt-5",
    plugins=[Mails(inbox), MailSorter("typesafe:jev-latest", inbox)],
)
```

`Mails` and `inbox` stand for your own tool plugin and the resource it controls.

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
  `` `mail.text` `` point into the state. A dotted path that the state lacks is
  logged once as a warning.
- `Options.add(name, criteria, method, **arguments)` ties an option to a call of a
  `@tool` method. The model reads the name and criteria, but not the call.
  Arguments are checked against the tool, and repeated names raise `ConfigError`.
- `recent(count)` returns the latest calls since the task began with their results,
  including the planner's. Pass them as `recent_actions=` when the model needs to know
  what already happened.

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
