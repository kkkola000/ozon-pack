from sqlalchemy.dialects.postgresql import insert

from pack_v2.infrastructure.models import AuditEvent
from pack_v2.shared.errors import Conflict

from .contracts import ReportUpdate
from .models import EconomicsReport


def _view(report):
    rows = report.rows if report else []
    income = sum(row["amount"] for row in rows if row["type"] == "income")
    expense = sum(row["amount"] for row in rows if row["type"] == "expense")
    return {
        "revision": report.revision if report else 0,
        "rows": rows,
        "income": income,
        "expense": expense,
        "net": income - expense,
    }


class Economics:
    def __init__(self, db):
        self.db = db

    @staticmethod
    def require_editor(actor):
        actor.require("economics_edit")

    def report(self, actor, year, month):
        actor.require("economics")
        with self.db.transaction() as tx:
            return _view(tx.get(EconomicsReport, (year, month)))

    def save(self, actor, year, month, update: ReportUpdate):
        self.require_editor(actor)
        rows = [row.model_dump() for row in update.rows]
        with self.db.transaction() as tx:
            tx.execute(insert(EconomicsReport).values(year=year, month=month).on_conflict_do_nothing())
            report = tx.get(EconomicsReport, (year, month), with_for_update=True)
            if report.rows == rows:
                return _view(report)
            if report.revision != update.revision:
                raise Conflict("Этот отчёт уже изменён. Откройте свежую версию, чтобы сверить строки")
            report.rows = rows
            report.revision += 1
            tx.add(
                AuditEvent(
                    kind="economics_report_saved",
                    actor_id=actor.id,
                    details={"year": year, "month": month, "revision": report.revision},
                )
            )
            return _view(report)
