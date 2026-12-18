from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import NamedTuple, Self

from harnessed.models import ToolDefinition

_K1 = 1.2
_B = 0.75
_NAME_WEIGHT = 3.0
_DESCRIPTION_WEIGHT = 1.0
_PARAMETER_WEIGHT = 0.5
_RELATIVE_CUTOFF = 0.25
_STOPWORDS = frozenset(
    {
        "a", "about", "all", "an", "and", "any", "are", "as", "at", "be", "by", "can",
        "do", "for", "from", "has", "have", "how", "i", "if", "in", "into", "is", "it",
        "its", "me", "my", "of", "on", "or", "so", "that", "the", "their", "them",
        "then", "there", "these", "this", "those", "to", "tool", "tools", "use", "was",
        "we", "what", "when", "where", "which", "who", "will", "with", "you", "your",
    }
)  # fmt: skip
_WORD = re.compile(r"[^\W_]+")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def rank_tools(queries: Sequence[str], tools: Sequence[ToolDefinition]) -> list[str]:
    """Rank tools for each query on its own and interleave the rankings.

    Interleaving gives every query its best matches before any query its second
    best, so one broad query cannot crowd out a narrow one under a result limit.
    """
    index = KeywordIndex(tools)
    rankings = [index.rank(query) for query in queries]
    depth = max((len(ranking) for ranking in rankings), default=0)
    names: dict[str, None] = {}
    for position in range(depth):
        names.update(
            dict.fromkeys(ranking[position] for ranking in rankings if position < len(ranking))
        )
    return list(names)


class KeywordIndex:
    """Okapi BM25 over tools, with name, description and parameters weighted as fields.

    Terms are split at non-alphanumeric characters and camelCase boundaries,
    lowercased and folded from common English plurals. Rare terms weigh more than
    terms most tools share, and a term repeated in a long description saturates.
    """

    def __init__(self, tools: Sequence[ToolDefinition]) -> None:
        self._documents = tuple(_Document.of(tool) for tool in tools)
        lengths = [document.length for document in self._documents]
        self._average_length = sum(lengths) / max(len(lengths), 1)
        self._weights = self._term_weights()

    def rank(self, query: str) -> list[str]:
        """Return the names of the tools matching a query, best first.

        Ties keep the order of the tools, and matches far below the best one are
        left out.
        """
        terms = set(_terms_of(query))
        scores = [self._score(document, terms) for document in self._documents]
        best = max(scores, default=0.0)
        if best <= 0:
            return []
        ranked = sorted(
            (-score, position)
            for position, score in enumerate(scores)
            if score >= best * _RELATIVE_CUTOFF
        )
        return [self._documents[position].name for _, position in ranked]

    def _term_weights(self) -> dict[str, float]:
        """Inverse document frequency, kept positive for terms every tool shares."""
        counts: dict[str, int] = {}
        for document in self._documents:
            for term in document.frequencies:
                counts[term] = counts.get(term, 0) + 1
        total = len(self._documents)
        return {
            term: math.log(1 + (total - count + 0.5) / (count + 0.5))
            for term, count in counts.items()
        }

    def _score(self, document: _Document, terms: set[str]) -> float:
        """The BM25 score of one tool for a set of query terms."""
        relative_length = document.length / self._average_length if self._average_length else 1.0
        saturation = _K1 * (1 - _B + _B * relative_length)
        total = 0.0
        for term in terms:
            frequency = document.frequencies.get(term, 0.0)
            if frequency:
                total += self._weights[term] * frequency * (_K1 + 1) / (frequency + saturation)
        return total


def _terms_of(text: str) -> list[str]:
    """Split text into the normalized terms both tools and queries are indexed by."""
    terms: list[str] = []
    for word in _WORD.findall(text):
        for part in _CAMEL_BOUNDARY.split(word):
            lowered = part.lower()
            if lowered and lowered not in _STOPWORDS:
                terms.append(_stem(lowered))
    return terms


class _Document(NamedTuple):
    name: str
    frequencies: Mapping[str, float]
    length: float

    @classmethod
    def of(cls, tool: ToolDefinition) -> Self:
        frequencies: dict[str, float] = {}
        fields = (
            (_NAME_WEIGHT, tool.name),
            (_DESCRIPTION_WEIGHT, tool.description),
            (_PARAMETER_WEIGHT, cls.parameter_text(tool.parameters)),
        )
        for weight, text in fields:
            for term in _terms_of(text):
                frequencies[term] = frequencies.get(term, 0.0) + weight
        length = sum(frequencies.values())
        return cls(tool.name, frequencies, length)

    @staticmethod
    def parameter_text(schema: Mapping[str, object]) -> str:
        """The names and descriptions of a JSON schema's top-level properties."""
        properties = schema.get("properties")
        if not isinstance(properties, Mapping):
            return ""
        parts: list[str] = []
        for name, field in properties.items():
            parts.append(str(name))
            description = field.get("description") if isinstance(field, Mapping) else None
            if isinstance(description, str):
                parts.append(description)
        return " ".join(parts)


def _stem(word: str) -> str:
    """Fold common English plurals, so that ``files`` matches ``file``."""
    if len(word) > 4 and word.endswith("ies"):
        return f"{word[:-3]}y"
    if word.endswith("sses"):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word
