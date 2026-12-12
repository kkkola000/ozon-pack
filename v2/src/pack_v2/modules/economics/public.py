from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from pack_v2.infrastructure.models import AuditEvent
from pack_v2.shared.errors import Conflict, DomainError

from .contracts import ReportUpdate
from .formulas import assign_ids, calculate, report_cells
from .models import EconomicsReport

BASE_IDS = {"income": "ZA", "expense": "ZB"}
BASE_BLOCKS = (
    {"id": BASE_IDS["income"], "kind": "income", "title": "Доходы"},
    {"id": BASE_IDS["expense"], "kind": "expense", "title": "Расходы"},
)


def _linked_rows(rows, blocks):
    kinds = {block["id"]: block["kind"] for block in blocks}
    linked = assign_ids(rows, blocks)
    for row in linked:
        block_id = row.get("block_id") or BASE_IDS.get(row["type"])
        if not block_id or kinds.get(block_id) != row["type"]:
            raise DomainError(f"Для строки {row['id']} выберите существующий блок")
        row["block_id"] = block_id
    return linked


def _view(report):
    blocks = [dict(block) for block in (report.blocks if report and report.blocks else BASE_BLOCKS)]
    rows = _linked_rows(report.rows, blocks) if report else []
    sums = {block["id"]: 0 for block in blocks}
    for row in rows:
        sums[row["block_id"]] += row["amount"]
    for cell in report_cells(rows):
        cell.setdefault("display_name", cell["name"])
    for block in blocks:
        block.setdefault("amount", sums[block["id"]])
    amounts = {block["kind"]: block["amount"] for block in blocks}
    income, expense = amounts["income"], amounts["expense"]
    return {
        "revision": report.revision if report else 0,
        "rows": rows,
        "blocks": blocks,
        "income": income,
        "expense": expense,
        "net": income - expense,
    }


def _chart_month(report):
    has_rows = any(row["type"] != "custom" for row in report["rows"])
    if not has_rows and not any(b.get("formula") for b in report["blocks"] if b["kind"] != "custom"):
        return None
    return {"income": report["income"], "expense": report["expense"], "net": report["net"]}


class Economics:
    def __init__(self, db):
        self.db = db

    @staticmethod
    def require_editor(actor):
        actor.require("economics_edit")

    def report_with_chart(self, actor, year, month):
        actor.require("economics")
        chart = [None] * 12
        selected = None
        with self.db.transaction() as tx:
            for saved in tx.scalars(select(EconomicsReport).where(EconomicsReport.year == year)):
                report = _view(saved)
                chart[saved.month - 1] = _chart_month(report)
                if saved.month == month:
                    selected = report
        return selected or _view(None), chart

    def save(self, actor, year, month, update: ReportUpdate):
        self.require_editor(actor)
        blocks = (
            [block.model_dump(exclude_none=True) for block in update.blocks]
            if update.blocks is not None
            else [dict(value) for value in BASE_BLOCKS]
        )
        primary = {block["id"]: block["kind"] for block in blocks if block["kind"] != "custom"}
        if primary != {value: key for key, value in BASE_IDS.items()}:
            raise DomainError("В отчёте должны быть основные блоки доходов и расходов")
        rows = _linked_rows([row.model_dump(exclude_none=True) for row in update.rows], blocks)
        results = calculate(rows, blocks)
        if results["errors"]:
            code, message = next(iter(results["errors"].items()))
            raise DomainError(f"{code}. {message}")
        for row in report_cells(rows):
            code = row["id"]
            row["amount"] = results["amounts"][code]
            row["display_name"] = results["names"][code]
            if row["name"].startswith("="):
                row.pop("formula", None)
        for block in blocks:
            block["amount"] = results["amounts"][block["id"]]
        with self.db.transaction() as tx:
            tx.execute(insert(EconomicsReport).values(year=year, month=month).on_conflict_do_nothing())
            report = tx.get(EconomicsReport, (year, month), with_for_update=True)
            previous = _view(report)
            if previous["rows"] == rows and previous["blocks"] == blocks:
                return previous
            if report.revision != update.revision:
                raise Conflict("Этот отчёт уже изменён. Откройте свежую версию, чтобы сверить строки")
            # An older editor sends only the parent value. Clearing the list must be explicit.
            detailed = {row["id"] for row in previous["rows"] if row.get("details")}
            if any(row.id in detailed and row.details is None for row in update.rows):
                raise Conflict("Обновите страницу, чтобы сохранить отчёт с детализацией")
            if update.blocks is None and report.blocks:
                stored = [{key: block[key] for key in block if key != "amount"} for block in report.blocks]
                if stored != list(BASE_BLOCKS) or any(
                    row.get("formula") or row["name"].startswith("=") for row in report.rows
                ):
                    raise Conflict("Обновите страницу, чтобы сохранить отчёт с блоками и формулами")
            report.rows = rows
            report.blocks = blocks
            report.revision += 1
            tx.add(
                AuditEvent(
                    kind="economics_report_saved",
                    actor_id=actor.id,
                    details={"year": year, "month": month, "revision": report.revision},
                )
            )
            return _view(report)
