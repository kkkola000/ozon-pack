from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_AMOUNT = 1_000_000_000_000
MAX_ROWS = 2000
MAX_NAME = 500
MIN_YEAR = 2000
MAX_YEAR = 2100
EntryType = Literal["income", "expense"]


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    type: EntryType
    name: str = Field(max_length=MAX_NAME)
    amount: int = Field(strict=True, ge=0, le=MAX_AMOUNT)

    @field_validator("name")
    @classmethod
    def name_required(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ord(char) < 32 for char in value):
            raise ValueError("Укажите наименование строки")
        return value


class ReportUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    revision: int = Field(strict=True, ge=0)
    rows: list[Entry] = Field(max_length=MAX_ROWS)
