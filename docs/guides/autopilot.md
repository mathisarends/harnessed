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
from enum import StrEnum
from typing import override

from pydantic import BaseModel, Field

from harnessed import Agent, ApprovalRules, Approvals
from harnessed.experimental.autopilot import Autopilot, Choice, Done, HandOff
from harnessed.models import ToolCall


class Cleanup(BaseModel):
    rule: str = Field(description="Which mails to delete and which to keep.")


class Action(StrEnum):
    DELETE = "delete"
    KEEP = "keep"


class MailCleaner(Autopilot[Cleanup]):
    def __init__(self, model: str, inbox: Inbox) -> None:
        super().__init__(model)
        self.inbox = inbox

    @override
    async def next_action(self, task: Cleanup) -> ToolCall | HandOff | Done:
        while mails := await self.inbox.unchecked(limit=20):
            answers = await self.decide(
                state={"rule": task.rule, "mails": mails},
                questions=[
                    Choice(
                        f"What does `rule` say about `mails[{index}]`?",
                        {Action.DELETE: None, Action.KEEP: None},
                    )
                    for index in range(len(mails))
                ],
            )
            delete: list[int] = []
            unsure: list[int] = []
            for mail, answer in zip(mails, answers, strict=True):
                if answer.probability < 0.9:
                    unsure.append(mail.id)
                elif answer.choice is Action.DELETE:
                    delete.append(mail.id)
                else:
                    await self.inbox.keep(mail.id)
            if delete:
                return self.call(Mails.delete, mail_ids=delete)
            if unsure:
                return HandOff(f"Unsure about mails {unsure}.")
        return Done("Every mail is checked.")


agent = Agent(
    model="openai:gpt-5",
    plugins=[Mails(inbox), MailCleaner("typesafe:jev-latest", inbox)],
    approvals=Approvals(rules=ApprovalRules(ask=[Mails.delete]), approver=ask_user),
)
```

`Mails` and `inbox` stand for your own tool plugin and the resource it controls, and
`ask_user` for your [approval callback](approvals.md).

One request decides about up to 20 mails, and one tool call deletes the clear cases.
The planner sees the unclear ones together, once no clear case is left in the batch.
It can delete them itself or call `autopilot` again with a better rule.

A decision model can be confident and wrong, and the planner reads about an action only
after it ran. Ask for approval before actions that cannot be undone, as above, or let
[`AutoReview`](approvals.md#review-an-approval-with-a-model) check them.

The task model becomes the parameters of a tool named `autopilot`, so its field
descriptions tell the planner what to fill in. Pass `description=` to the constructor
to say when the planner should use the tool. A subclass that overrides `setup` must
await `super().setup(scope)`.

## Ask typed questions

The question types follow the TypeSafe SDK. Each one determines the type of its answer:

| Question | Answer |
| --- | --- |
| `Noul(instructions, true=..., false=...)` | `NoulAnswer`: `noul`, the probability of yes |
| `Choice(instructions, criteria)` | `ChoiceAnswer`: `choice`, its `probability`, `confidence` and all `probabilities` |
| `Score(instructions, criteria)` | `ScoreAnswer`: `score`, `confidence` and `probabilities` by level |

`decide()` answers a single question with one answer, and a tuple of questions with a
tuple in the same order. Type checkers know each answer's type for up to four
questions. A list with questions of one type, such as one `Noul` per topic, works too.

The criteria of a `Choice` map each option to its meaning, or to `None`. With `StrEnum`
members as options, `choice` is the member. The criteria of a `Score` describe its
levels in order, starting at 0. `true` and `false` optionally say what yes and no mean.

You choose the thresholds, and `next_action` may ask several times or not at all.

## Turn an answer into a tool call

`self.call(method, **arguments)` builds a call of a `@tool` method and checks its
arguments. An answer can fill in an argument:

```python
folders = {folder.name: folder.description for folder in self.inbox.folders}
urgent, target = await self.decide(
    state={"mail": mail},
    questions=(
        Noul("Does `mail.text` need an answer today?"),
        Choice("Which folder fits `mail`?", folders),
    ),
)
if urgent.noul > 0.5 or target.probability < 0.8:
    return HandOff(f"Look at mail {mail.id}.")
return self.call(Mails.move, mail_id=mail.id, folder=target.choice)
```

When the options belong to different tools, let the model choose between the calls:

```python
actions = {
    "archive": self.call(Mails.move, mail_id=mail.id, folder="Archive"),
    "delete": self.call(Mails.delete, mail_ids=[mail.id]),
}
action = await self.decide(
    state={"mail": mail},
    questions=Choice("What should happen to `mail`?", dict.fromkeys(actions)),
)
return actions[action.choice]
```

The model reads only the names and criteria, not the calls. Give every option its own
name, because a repeated key silently replaces the earlier one. Return a plain
`ToolCall` for tools without a method, such as those of an MCP server.

## Control what the model sees

The decision model receives the `state` and `questions` you pass to `decide()` and
nothing else: no conversation, system prompt or tool schemas. Both reach it
unchanged, as JSON.

- `state` is a mapping or a Pydantic model. Leave out what the questions do not need.
- Instructions, criteria, `true` and `false` take text or JSON. Backticked paths such as
  `` `mail.text` `` point into the state. A dotted path that the state lacks is
  logged once as a warning.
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
| The decision model is unavailable or its answer does not fit the questions | Like `HandOff`; the second time in a row like `Done` |
| A new message arrives during the task | The planner takes a step, then the autopilot continues |
| The step is reserved for a [final summary](sessions.md#step-progress-and-a-reserved-summary) | The planner writes it |

`recent_actions` is sent as part of the state but ignored when looking for repeats,
because it changes with every action. Put a value that shows progress, such as a wait
count, into the state if repeating a call is intended.

Catch `ProviderError` from `decide()` to react to a failed request yourself, for example
to retry with a smaller state.

The planner's step may also be another call of `autopilot`. Its task replaces the current
one completely. A task ends with its turn, and the planner ends it early by answering
without a tool call. A turn that [resumes after a crash](sessions.md#resume-after-a-crash)
continues with the autopilot. Every action counts as a step, so set `Limits(max_steps=...)` accordingly.

## What the planner sees

At each hand-over the planner reads one message with your reason and the actions
taken since its last step. It replaces their tool calls and results in the planner's
requests, which keeps them short and their prefix stable. The session keeps every
message.

Decision usage is recorded with `UsagePurpose.DECISION` and the decision model's
`ModelInfo`, and counts toward token budgets. The autopilot selects actions through
[`DecideStep`](plugins.md#choose-the-next-step). Each `StepToolsSelectedEvent`
records a local tool call without adding a planner request.
