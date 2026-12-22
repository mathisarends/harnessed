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

Set `TYPESAFE_API_KEY` for `typesafe:` models. Any PydanticAI
[`DecisionModel`](https://ai.pydantic.dev/models/decision/) works in place of the
model name.

## Write an autopilot

Subclass `Autopilot` with a Pydantic model for the task and implement `next_action`.
It runs before every step the autopilot takes:

```python
from typing import override

from pydantic import BaseModel, Field

from harnessed import Agent
from harnessed.experimental.autopilot import Autopilot, Done, HandOff, Noul, Options
from harnessed.models import ToolCall


class Sorting(BaseModel):
    rule: str = Field(description="How to sort the inbox, in one sentence.")


class Situation(BaseModel):
    rule: str
    mail: Mail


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
        for target in self.inbox.folders:
            options.add(
                target.name, target.description, Mails.move, mail_id=mail.id, folder=target.name
            )

        urgent, folder = await self.decide(
            state=Situation(rule=task.rule, mail=mail),
            questions=(
                Noul("Does `mail.text` need an answer today?"),
                options.choice("Which folder fits `mail`?"),
            ),
        )
        if urgent.noul > 0.5:
            return HandOff(f"Mail {mail.id} needs an answer: {mail.subject}")
        if folder.probability < 0.8:
            return HandOff(f"No folder clearly fits mail {mail.id}.")
        return folder.call


agent = Agent(
    model="openai:gpt-5",
    plugins=[Mails(inbox), MailSorter("typesafe:jev-latest", inbox)],
)
```

`Mail`, `Mails` and `inbox` stand for your own mail model, tool plugin and the
resource it controls.

The task model becomes the parameters of a tool named `autopilot`, so its field
descriptions tell the planner what to fill in. Pass `description=` to the constructor
to say when the planner should use the tool. A subclass that overrides `setup` must
await `super().setup(scope)`.

## Ask typed questions

The question types follow the TypeSafe SDK. Each one determines the type of its answer:

| Question | Answer |
| --- | --- |
| `Noul(instructions, criteria)` | `NoulAnswer`: `noul`, the probability of yes |
| `Choice(instructions, criteria)` | `ChoiceAnswer`: `choice`, its `probability`, `confidence` and all `probabilities` |
| `options.choice(instructions)` | `OptionAnswer`: a `ChoiceAnswer` with the `call` of the chosen option |
| `Score(instructions, criteria)` | `ScoreAnswer`: `score`, `confidence` and `probabilities` by level |

`decide()` answers a single question with one answer, and a tuple of questions with a
tuple in the same order. Type checkers know each answer's type for up to four
questions. A list with questions of one type, such as one `Noul` per topic, works too.

The criteria of a `Score` describe its levels in order, starting at 0. Those of a
`Choice` map each option to its meaning, or to `None`. With `StrEnum` members as
options, `choice` is the member:

```python
class Priority(StrEnum):
    HIGH = "high"
    LOW = "low"


priority = await self.decide(
    state={"mail": mail},
    questions=Choice(
        "How urgent is `mail`?",
        {Priority.HIGH: "Needs an answer today", Priority.LOW: None},
    ),
)
if priority.choice is Priority.HIGH:
    return HandOff(f"Mail {mail.id} is urgent.")
```

You choose the thresholds, and `next_action` may ask several times or not at all. It can
also return a `ToolCall` of its own, for example for an MCP tool.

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
  Arguments are checked against the tool. A repeated name raises `ConfigError`, and
  so does `choice()` without any option.
- `recent(count)` returns the latest calls since the task began with their results,
  including the planner's. Pass them as `recent_actions=` when the model needs to know
  what already happened.

Each answered request is recorded as an `AutopilotDecisionEvent` with the exact state
and the questions and answers in the order you asked. Read them from `result.events` to
collect real situations for tests. They contain whatever you put into the state.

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
