from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_AMOUNT = 1_000_000_000_000
MAX_ROWS = 2000
MAX_NAME = 500
MAX_FORMULA = 240
MIN_YEAR = 2000
MAX_YEAR = 2100
EntryType = Literal["income", "expense", "custom"]
CellId = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9]$")]
Formula = Annotated[str, Field(max_length=MAX_FORMULA)]


class NamedAmount(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    name: str = Field(max_length=MAX_NAME)
    amount: int = Field(strict=True, ge=0, le=MAX_AMOUNT)

    @field_validator("name")
    @classmethod
    def name_required(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ord(char) < 32 for char in value):
            raise ValueError("Укажите наименование строки")
        return value


class Entry(NamedAmount):
    type: EntryType


class ReportDetail(NamedAmount):
    id: CellId | None = None
    formula: Formula | None = None


class ReportEntry(Entry):
    details: list[ReportDetail] | None = Field(default=None, max_length=MAX_ROWS)
    id: CellId | None = None
    block_id: CellId | None = None
    formula: Formula | None = None


class ReportBlock(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    id: CellId
    kind: EntryType
    title: str = Field(min_length=1, max_length=120)
    formula: Formula | None = None

    @field_validator("title")
    @classmethod
    def title_required(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ord(char) < 32 for char in value):
            raise ValueError("Укажите заголовок блока")
        return value


class ReportUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    revision: int = Field(strict=True, ge=0)
    rows: list[ReportEntry] = Field(max_length=MAX_ROWS)
    blocks: list[ReportBlock] | None = Field(default=None, max_length=MAX_ROWS)


class CalculationDetail(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    id: CellId
    name: str = Field(default="", max_length=MAX_NAME)
    amount: int | None = Field(strict=True, ge=-MAX_AMOUNT, le=MAX_AMOUNT)
    formula: Formula | None = None


class CalculationCell(CalculationDetail):
    block_id: CellId | None = None
    details: list[CalculationDetail] | None = Field(default=None, max_length=MAX_ROWS)


class Calculation(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    rows: list[CalculationCell] = Field(max_length=MAX_ROWS)
    blocks: list[ReportBlock] | None = Field(default=None, max_length=MAX_ROWS)
