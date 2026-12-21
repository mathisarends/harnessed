import json
from collections.abc import Mapping
from functools import cache
from typing import ClassVar, Self

from pydantic import ConfigDict, TypeAdapter, ValidationError

from harnessed.errors import SessionFormatError
from harnessed.models import VALUE_CONFIG, JSONValue

STORAGE_CONFIG = ConfigDict(**VALUE_CONFIG, ser_json_bytes="base64", val_json_bytes="base64")

type StoredDocument = Mapping[str, JSONValue] | str | bytes


class StoredValue:
    __slots__ = ()
    _document_name: ClassVar[str]

    @classmethod
    def from_dict(cls, payload: Mapping[str, JSONValue]) -> Self:
        try:
            encoded = json.dumps(dict(payload), allow_nan=False)
        except (TypeError, ValueError) as error:
            raise SessionFormatError(f"Invalid {cls._document_name}") from error
        return cls.from_json(encoded)

    @classmethod
    def from_json(cls, payload: str | bytes) -> Self:
        return read_document(cls, payload, name=cls._document_name)

    def to_dict(self) -> dict[str, JSONValue]:
        return json.loads(self.to_json())

    def to_json(self) -> str:
        return _adapter(type(self)).dump_json(self).decode("utf-8")


def read_document[T: StoredValue](kind: type[T], payload: str | bytes, *, name: str) -> T:
    try:
        return _adapter(kind).validate_json(payload, extra="ignore")
    except (ValueError, TypeError) as error:
        raise SessionFormatError(f"Invalid {name}: {_reason(error)}") from error


def _reason(error: ValidationError | ValueError | TypeError) -> str:
    if isinstance(error, ValidationError):
        problems = error.errors(include_input=False, include_context=False, include_url=False)
        return "; ".join(
            f"{'.'.join(map(str, problem['loc']))}: {problem['msg']}" for problem in problems[:3]
        )
    return str(error)


@cache
def _adapter[T](kind: type[T]) -> TypeAdapter[T]:
    return TypeAdapter(kind)
