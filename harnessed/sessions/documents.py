"""How stored session documents are read and written.

Reading ignores fields it does not know, and a new field needs a default. An
additive change therefore reads every earlier document without a version or a
migration step. Live values stay strict; only decoding is tolerant.
"""

import json
from collections.abc import Mapping
from functools import cache
from typing import ClassVar, Self

from pydantic import ConfigDict, TypeAdapter, ValidationError

from harnessed.errors import SessionFormatError
from harnessed.models.values import VALUE_CONFIG, JSONValue

STORAGE_CONFIG = ConfigDict(**VALUE_CONFIG, ser_json_bytes="base64", val_json_bytes="base64")
"""Pydantic settings shared by every stored session document."""

type StoredDocument = Mapping[str, JSONValue] | str | bytes
"""A stored JSON document as a dict, text or bytes."""


class StoredValue:
    """JSON encodings of a stored document; none of them perform I/O."""

    __slots__ = ()
    _document_name: ClassVar[str]

    @classmethod
    def from_dict(cls, payload: Mapping[str, JSONValue]) -> Self:
        """Read a JSON mapping with the same resource and tuple encodings as JSON text."""
        try:
            encoded = json.dumps(dict(payload), allow_nan=False)
        except (TypeError, ValueError) as error:
            raise SessionFormatError(f"Invalid {cls._document_name}") from error
        return cls.from_json(encoded)

    @classmethod
    def from_json(cls, payload: str | bytes) -> Self:
        """Validate a stored document, ignoring fields this version does not know."""
        try:
            return _adapter(cls).validate_json(payload, extra="ignore")
        except (ValueError, TypeError) as error:
            raise SessionFormatError(f"Invalid {cls._document_name}: {_reason(error)}") from error

    def to_json(self) -> str:
        """Serialize the canonical document, e.g. for a text column."""
        return _adapter(type(self)).dump_json(self).decode("utf-8")

    def to_dict(self) -> dict[str, JSONValue]:
        """Return the canonical JSON document as Python values, e.g. for a JSONB column."""
        return json.loads(self.to_json())


def _reason(error: ValidationError | ValueError | TypeError) -> str:
    """Name the failing fields without echoing stored conversation content."""
    if isinstance(error, ValidationError):
        problems = error.errors(include_input=False, include_context=False, include_url=False)
        return "; ".join(
            f"{'.'.join(map(str, problem['loc']))}: {problem['msg']}" for problem in problems[:3]
        )
    return str(error)


@cache
def _adapter[T](kind: type[T]) -> TypeAdapter[T]:
    # Building an adapter costs about as much as validating one message.
    return TypeAdapter(kind)
