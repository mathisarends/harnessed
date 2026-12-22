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
    from pydantic_ai.models import decision as native
    from pydantic_ai.models import infer_model
except ModuleNotFoundError as missing:
    raise ExtraNotInstalled(
        "Install the typesafe extra with: uv add 'harnessed[typesafe]'"
    ) from missing


@dataclass(frozen=True, slots=True)
class Response:
    answers: tuple[native.DecisionAnswer, ...]
    model: str
    usage: ModelUsage

    def answers_json(self) -> tuple[dict[str, JsonValue], ...]:
        return tuple(_ANSWERS_ADAPTER.dump_python(self.answers, mode="json", exclude_none=True))


@dataclass(frozen=True, slots=True)
class Inquiry:
    state: Mapping[str, JsonValue]
    questions: tuple[native.DecisionQuestion, ...]
    situation: str

    @classmethod
    def of(
        cls,
        state: Mapping[str, object] | BaseModel,
        questions: tuple[native.DecisionQuestion, ...],
        recent_actions: Sequence[object] | None,
    ) -> Self:
        if isinstance(state, BaseModel):
            shown = state.model_dump(mode="json")
        else:
            shown = _STATE_ADAPTER.dump_python(dict(state), mode="json")
        situation = dumps([shown, _questions_json(questions)], sort_keys=True)
        if recent_actions is not None:
            if _RECENT_ACTIONS in shown:
                raise ConfigError("Pass recent_actions as an argument or in the state, not both")
            shown |= _STATE_ADAPTER.dump_python(
                {_RECENT_ACTIONS: list(recent_actions)}, mode="json"
            )
        return cls(MappingProxyType(shown), questions, situation)

    @property
    def text(self) -> str:
        sent = {"state": dict(self.state), "questions": self.questions_json()}
        return dumps(sent, ensure_ascii=False)

    def questions_json(self) -> tuple[dict[str, JsonValue], ...]:
        return _questions_json(self.questions)

    def unresolved_paths(self) -> Iterator[str]:
        for question in self.questions:
            for text in _texts(question.instructions):
                for path in _STATE_PATH.findall(text):
                    if not _resolves(self.state, path):
                        yield path

    async def ask(self, model: native.DecisionModel) -> Response:
        named = {f"question_{index}": item for index, item in enumerate(self.questions, start=1)}
        request = native.DecisionRequest(state=dict(self.state), questions=named)
        try:
            response = await model.decide(request, {})
        except (ModelAPIError, UnexpectedModelBehavior) as error:
            raise ProviderError(
                f"The decision model did not answer: {error}",
                status_code=getattr(error, "status_code", None),
            ) from error
        if response.answers.keys() != named.keys():
            raise ProviderError("The decision model did not answer every question")
        answers = tuple(response.answers[name] for name in named)
        return Response(answers, response.model_name, _usage(response))


def resolve_model(model: str | native.DecisionModel) -> native.DecisionModel:
    if isinstance(model, str):
        try:
            resolved = infer_model(model)
        except (ImportError, UserError, ValueError) as error:
            raise ConfigError(f"Unable to configure the decision model: {error}") from error
    else:
        resolved = model
    if not isinstance(resolved, native.DecisionModel):
        raise ConfigError("Autopilot requires a decision model such as 'typesafe:jev-latest'")
    return resolved


_RECENT_ACTIONS = "recent_actions"
_STATE_PATH = re.compile(r"`([A-Za-z_]\w*(?:\.\w+|\[\d+\])+)`")
_STATE_ADAPTER: TypeAdapter[dict[str, object]] = TypeAdapter(dict[str, object])
_QUESTIONS_ADAPTER: TypeAdapter[tuple[native.DecisionQuestion, ...]] = TypeAdapter(
    tuple[native.DecisionQuestion, ...]
)
_ANSWERS_ADAPTER: TypeAdapter[tuple[native.DecisionAnswer, ...]] = TypeAdapter(
    tuple[native.DecisionAnswer, ...]
)


def _questions_json(
    questions: tuple[native.DecisionQuestion, ...],
) -> tuple[dict[str, JsonValue], ...]:
    return tuple(_QUESTIONS_ADAPTER.dump_python(questions, mode="json", exclude_none=True))


def _usage(response: native.DecisionResponse) -> ModelUsage:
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
