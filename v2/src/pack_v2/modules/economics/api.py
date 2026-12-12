from datetime import datetime
from decimal import Decimal
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, File, Form, Path, Query, Request, UploadFile

from pack_v2.web.deps import check_csrf, current
from pack_v2.web.query import money
from pack_v2.web.views import render

from . import imports
from .contracts import (
    MAX_AMOUNT,
    MAX_FORMULA,
    MAX_NAME,
    MAX_ROWS,
    MAX_YEAR,
    MIN_YEAR,
    Calculation,
    EntryType,
    ReportUpdate,
)
from .formulas import CELL_LETTERS, CELL_SUFFIX, calculate

MSK = ZoneInfo("Europe/Moscow")
MONTHS = (
    "Январь",
    "Февраль",
    "Март",
    "Апрель",
    "Май",
    "Июнь",
    "Июль",
    "Август",
    "Сентябрь",
    "Октябрь",
    "Ноябрь",
    "Декабрь",
)


def _rubles(cents):
    return money(Decimal(cents) / 100) + " ₽"


def build_router():
    router = APIRouter()

    @router.get("/reports/economics")
    def page(
        request: Request,
        year: Annotated[int | None, Query(ge=MIN_YEAR, le=MAX_YEAR)] = None,
        month: Annotated[int | None, Query(ge=1, le=12)] = None,
    ):
        saved = current(request)
        now = datetime.now(MSK)
        year, month = year or now.year, month or now.month
        report, chart = request.app.state.economics.report_with_chart(saved.user, year, month)
        return render(
            request,
            "economics.html",
            saved=saved,
            title="Экономика",
            active_tab="economics",
            report=report,
            chart=chart,
            year=year,
            month=month,
            months=MONTHS,
            years=range(MAX_YEAR, MIN_YEAR - 1, -1),
            can_edit=saved.user.can("economics_edit"),
            rubles=_rubles,
            edit_amount=lambda cents: f"{Decimal(cents) / 100:,.2f}".replace(",", " ").replace(".", ","),
            max_rows=MAX_ROWS,
            max_name=MAX_NAME,
            max_amount=MAX_AMOUNT,
            max_formula=MAX_FORMULA,
            cell_letters=CELL_LETTERS,
            cell_suffix=CELL_SUFFIX,
            max_source_rows=imports.MAX_SOURCE_ROWS,
        )

    @router.put("/api/v2/economics/{year}/{month}")
    def save(
        request: Request,
        year: Annotated[int, Path(ge=MIN_YEAR, le=MAX_YEAR)],
        month: Annotated[int, Path(ge=1, le=12)],
        payload: ReportUpdate,
    ):
        saved = current(request)
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
        return request.app.state.economics.save(saved.user, year, month, payload)

    @router.post("/api/v2/economics/calculate")
    def preview_formulas(request: Request, payload: Calculation):
        saved = current(request)
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
        request.app.state.economics.require_editor(saved.user)
        return calculate(
            [row.model_dump() for row in payload.rows],
            [block.model_dump() for block in payload.blocks] if payload.blocks is not None else (),
        )

    @router.post("/api/v2/economics/import")
    def preview(
        request: Request,
        file: Annotated[UploadFile, File()],
        kind: Annotated[EntryType, Form()],
        name: Annotated[str, Form(max_length=2)],
        amount: Annotated[str, Form(max_length=2)],
        first_row: Annotated[int, Form(ge=1, le=imports.MAX_SOURCE_ROWS)],
        sheet: Annotated[int, Form(ge=1)] = 1,
    ):
        saved = current(request)
        check_csrf(saved, request.headers.get("x-csrf-token", ""))
        request.app.state.economics.require_editor(saved.user)
        data = file.file.read(imports.MAX_BYTES + 1)
        return imports.preview(data, file.filename or "", kind, name, amount, first_row, sheet)

    return router
