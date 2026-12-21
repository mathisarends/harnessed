from enum import Enum
from typing import Annotated

from pydantic import ConfigDict, Field, TypeAdapter


class OutputLimit(Enum):
    INHERIT = "inherit"


type OutputLimitSetting = Annotated[int, Field(ge=256)] | OutputLimit | None
_LIMIT_ADAPTER = TypeAdapter(
    OutputLimitSetting, config=ConfigDict(strict=True, hide_input_in_errors=True)
)


def validate_output_limit(value: OutputLimitSetting) -> OutputLimitSetting:
    return _LIMIT_ADAPTER.validate_python(value)
