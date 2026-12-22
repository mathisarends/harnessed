import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from json import dumps
from types import MappingProxyType
from typing import Self

from pydantic import BaseModel, JsonValue, TypeAdapter

from harnessed.errors import ConfigError, ExtraNotInstalled, ProviderError
from harnessed.models import ModelUsage

try:
    from pydantic_ai import ModelAPIError, UnexpectedModelBehavior, UserError
    from pydantic_ai.models import infer_model
    from pydantic_ai.models.decision import (
        ChoiceAnswer,
        ChoiceQuestion,
        DecisionAnswer,
        DecisionModel,
        DecisionQuestion,
        DecisionRequest,
        DecisionResponse,
        NoulAnswer,
        ScoreAnswer,
    )
except ModuleNotFoundError as missing:
    raise ExtraNotInstalled(
        "Install the typesafe extra with: uv add 'harnessed[typesafe]'"
    ) from missing


@dataclass(frozen=True, slots=True)
class Answers:
    nouls: Mapping[str, NoulAnswer]
    choices: Mapping[str, ChoiceAnswer]
    scores: Mapping[str, ScoreAnswer]

    @classmethod
    def sorted_by_kind(cls, answers: Mapping[str, DecisionAnswer]) -> Self:
        nouls: dict[str, NoulAnswer] = {}
        choices: dict[str, ChoiceAnswer] = {}
        scores: dict[str, ScoreAnswer] = {}
        for name, answer in answers.items():
            match answer:
                case NoulAnswer():
                    nouls[name] = answer
                case ChoiceAnswer():
                    choices[name] = answer
                case ScoreAnswer():
                    scores[name] = answer
        return cls(MappingProxyType(nouls), MappingProxyType(choices), MappingProxyType(scores))


@dataclass(frozen=True, slots=True)
class Inquiry:
    state: Mapping[str, JsonValue]
    questions: Mapping[str, DecisionQuestion]
    situation: str

    @classmethod
    def of(
        cls,
        state: Mapping[str, object] | BaseModel,
        questions: Mapping[str, DecisionQuestion],
        recent_actions: Sequence[object] | None,
    ) -> Self:
        if isinstance(state, BaseModel):
            shown = state.model_dump(mode="json")
        else:
            shown = _STATE_ADAPTER.dump_python(dict(state), mode="json")
        asked = dict(questions)
        situation = dumps([shown, questions_json(asked)], sort_keys=True)
        if recent_actions is not None:
            if _RECENT_ACTIONS in shown:
                raise ConfigError("Pass recent_actions as an argument or in the state, not both")
            shown |= _STATE_ADAPTER.dump_python(
                {_RECENT_ACTIONS: list(recent_actions)}, mode="json"
            )
        return cls(MappingProxyType(shown), MappingProxyType(asked), situation)

    @property
    def text(self) -> str:
        sent = {"state": dict(self.state), "questions": questions_json(self.questions)}
        return dumps(sent, ensure_ascii=False)

    def unresolved_paths(self) -> Iterator[str]:
        for question in self.questions.values():
            for text in _texts(question.instructions):
                for path in _STATE_PATH.findall(text):
                    if not _resolves(self.state, path):
                        yield path

    async def ask(self, model: DecisionModel) -> DecisionResponse:
        request = DecisionRequest(state=dict(self.state), questions=dict(self.questions))
        try:
            response = await model.decide(request, {})
        except (ModelAPIError, UnexpectedModelBehavior) as error:
            raise ProviderError(
                f"The decision model did not answer: {error}",
                status_code=getattr(error, "status_code", None),
            ) from error
        if response.answers.keys() != self.questions.keys() or not all(
            _answers(question, response.answers[name]) for name, question in self.questions.items()
        ):
            raise ProviderError("The decision model answered something else than it was asked")
        return response


def resolve_model(model: str | DecisionModel) -> DecisionModel:
    if isinstance(model, str):
        try:
            resolved = infer_model(model)
        except (ImportError, UserError, ValueError) as error:
            raise ConfigError(f"Unable to configure the decision model: {error}") from error
    else:
        resolved = model
    if not isinstance(resolved, DecisionModel):
        raise ConfigError("Autopilot requires a decision model such as 'typesafe:jev-latest'")
    return resolved


def decision_usage(response: DecisionResponse) -> ModelUsage:
    usage = response.usage
    return ModelUsage(
        usage.input_tokens,
        usage.output_tokens,
        usage.cache_read_tokens,
        usage.cache_write_tokens,
        reasoning_tokens=0,
        cost=float(usage.cost) if usage.cost is not None else None,
        cache_write_1h_tokens=0,
    )


def questions_json(questions: Mapping[str, DecisionQuestion]) -> dict[str, JsonValue]:
    return _QUESTIONS_ADAPTER.dump_python(dict(questions), mode="json", exclude_none=True)


def answers_json(answers: Mapping[str, DecisionAnswer]) -> dict[str, JsonValue]:
    return _ANSWERS_ADAPTER.dump_python(dict(answers), mode="json", exclude_none=True)


_RECENT_ACTIONS = "recent_actions"
_STATE_PATH = re.compile(r"`([A-Za-z_]\w*(?:\.\w+|\[\d+\])+)`")
_STATE_ADAPTER: TypeAdapter[dict[str, object]] = TypeAdapter(dict[str, object])
_QUESTIONS_ADAPTER: TypeAdapter[dict[str, DecisionQuestion]] = TypeAdapter(
    dict[str, DecisionQuestion]
)
_ANSWERS_ADAPTER: TypeAdapter[dict[str, DecisionAnswer]] = TypeAdapter(dict[str, DecisionAnswer])


def _answers(question: DecisionQuestion, answer: DecisionAnswer) -> bool:
    if isinstance(question, ChoiceQuestion):
        return (
            isinstance(answer, ChoiceAnswer)
            and answer.choice in question.criteria
            and answer.choice in answer.probabilities
        )
    return question.type == answer.type


def _texts(instructions: JsonValue) -> Iterator[str]:
    match instructions:
        case str():
            yield instructions
        case dict():
            for value in instructions.values():
                yield from _texts(value)
        case list():
            for value in instructions:
                yield from _texts(value)


def _resolves(state: Mapping[str, JsonValue], path: str) -> bool:
    value: object = state
    for part in re.findall(r"\w+", path):
        match value:
            case Mapping() if part in value:
                value = value[part]
            case list() if part.isdecimal() and int(part) < len(value):
                value = value[int(part)]
            case _:
                return False
    return True
