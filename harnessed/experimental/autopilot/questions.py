from collections.abc import Mapping, Sequence
from dataclasses import KW_ONLY, dataclass
from types import MappingProxyType
from typing import Protocol

from pydantic import JsonValue

from harnessed.errors import ConfigError, ProviderError
from harnessed.models import freeze, to_dict

from .decisions import native

type Content = str | float | Mapping[str, Content] | Sequence[Content] | None


class Question[AnswerT](Protocol):
    """A question for a decision model whose answer has a known type."""

    def request(self) -> native.DecisionQuestion:
        """Return the question as the decision model receives it."""
        ...

    def read(self, answer: native.DecisionAnswer) -> AnswerT:
        """Return the typed answer, or raise ProviderError if it does not fit the question."""
        ...


@dataclass(frozen=True, slots=True)
class NoulAnswer:
    noul: float


@dataclass(frozen=True, slots=True)
class ChoiceAnswer[OptionT: str]:
    choice: OptionT
    confidence: float
    probabilities: Mapping[OptionT, float]

    @property
    def probability(self) -> float:
        return self.probabilities[self.choice]


@dataclass(frozen=True, slots=True)
class ScoreAnswer:
    score: float
    confidence: float
    probabilities: Mapping[int, float]


@dataclass(frozen=True, slots=True)
class Noul:
    instructions: Content
    _: KW_ONLY
    true: Content = None
    false: Content = None

    def request(self) -> native.DecisionQuestion:
        criteria = None
        if self.true is not None or self.false is not None:
            criteria = native.NoulCriteria(true=_json(self.true), false=_json(self.false))
        return native.NoulQuestion(instructions=_json(self.instructions), criteria=criteria)

    def read(self, answer: native.DecisionAnswer) -> NoulAnswer:
        if not isinstance(answer, native.NoulAnswer):
            raise _unfitting(answer)
        return NoulAnswer(answer.noul)


@dataclass(frozen=True, slots=True)
class Choice[OptionT: str]:
    instructions: Content
    criteria: Mapping[OptionT, Content]

    def __post_init__(self) -> None:
        if not self.criteria:
            raise ConfigError("A choice needs at least one option")

    def request(self) -> native.DecisionQuestion:
        criteria = {str(option): _json(meaning) for option, meaning in self.criteria.items()}
        return native.ChoiceQuestion(instructions=_json(self.instructions), criteria=criteria)

    def read(self, answer: native.DecisionAnswer) -> ChoiceAnswer[OptionT]:
        options = {str(option): option for option in self.criteria}
        if (
            not isinstance(answer, native.ChoiceAnswer)
            or answer.choice not in options
            or answer.choice not in answer.probabilities
        ):
            raise _unfitting(answer)
        probabilities = {
            option: answer.probabilities[name]
            for name, option in options.items()
            if name in answer.probabilities
        }
        return ChoiceAnswer(
            options[answer.choice], answer.confidence, MappingProxyType(probabilities)
        )


@dataclass(frozen=True, slots=True)
class Score:
    instructions: Content
    criteria: Sequence[Content]

    def __post_init__(self) -> None:
        if not self.criteria:
            raise ConfigError("A score needs at least one level")

    def request(self) -> native.DecisionQuestion:
        criteria = [_json(level) for level in self.criteria]
        return native.ScoreQuestion(instructions=_json(self.instructions), criteria=criteria)

    def read(self, answer: native.DecisionAnswer) -> ScoreAnswer:
        if not isinstance(answer, native.ScoreAnswer):
            raise _unfitting(answer)
        probabilities = MappingProxyType(dict(answer.probabilities))
        return ScoreAnswer(answer.score, answer.confidence, probabilities)


def _json(content: Content) -> JsonValue:
    return to_dict(freeze(content))


def _unfitting(answer: native.DecisionAnswer) -> ProviderError:
    return ProviderError(f"The decision model gave a {answer.type} answer that does not fit")
