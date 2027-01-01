"""Completed assembly facts and audit views. Cancellations never create shipment facts."""

import csv
import io
import logging
import re
from datetime import UTC, datetime, time, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import String, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert

from pack_v2.infrastructure.error_events import TECHNICAL_EVENTS
from pack_v2.infrastructure.jobs import Queue, enqueue
from pack_v2.infrastructure.models import AuditEvent
from pack_v2.shared.errors import Conflict, DomainError

from .models import ReportSettings, ShipmentCompletion

MSK = ZoneInfo("Europe/Moscow")

_FAILED_EVENTS = {
    "assembly_error",
    "instance_submission_rejected",
    "yandex_instance_data_not_written",
    "returns_missing",
    "sticker_archive_expired",
}


def _journal_success(event):
    if isinstance(result := event.details.get("ok"), bool):
        return result
    if event.kind == "print_delivery_result":
        return event.details.get("state") in ("browser", "submitted")
    return event.kind not in _FAILED_EVENTS and not event.kind.endswith(
        ("_error", "_failed", "_failure_observed", "_retrying", "_stale")
    )


def day_of(moment, cutoff):
    local = moment.astimezone(MSK)
    return local.date() + timedelta(days=local.time().replace(tzinfo=None) >= time.fromisoformat(cutoff))


def csv_value(value):
    value = str(value or "")
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")) else value


class Reports:
    @staticmethod
    def import_settings(tx, values):
        value = values.get("report_cutoff") or "18:00"
        if not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", value):
            raise DomainError("Некорректное время отчётного дня старой панели")
        row = tx.get(ReportSettings, 1)
        if row is None:
            row = ReportSettings(id=1, revision=0)
            tx.add(row)
        row.cutoff, row.revision = value, row.revision + 1

    def __init__(self, db, connections, assembly, orders, identity):
        self.db, self.connections, self.assembly, self.orders, self.identity = (
            db,
            connections,
            assembly,
            orders,
            identity,
        )

    def settings(self, actor):
        actor.require("settings")
        with self.db.transaction(actor) as tx:
            row = tx.get(ReportSettings, 1)
            return {"cutoff": row.cutoff if row else "18:00", "revision": row.revision if row else 0}

    def set_cutoff(self, actor, cutoff, revision):
        actor.require("settings")
        if not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", cutoff):
            raise DomainError("Время закрытия дня: ЧЧ:ММ, по Москве")
        with self.db.transaction(actor) as tx:
            tx.execute(text("SELECT pg_advisory_xact_lock(721047229)"))
            row = tx.get(ReportSettings, 1, with_for_update=True)
            if row is None:
                row = ReportSettings(id=1, cutoff="18:00", revision=0)
                tx.add(row)
            if row.revision != revision:
                raise Conflict("Настройки изменились. Обновите страницу")
            row.cutoff, row.revision = cutoff, row.revision + 1
            tx.add(
                AuditEvent(
                    kind="report_cutoff_set",
                    actor_id=actor.id,
                    details={"message": "Отчётный день закрывается в " + cutoff + " МСК"},
                )
            )
            return {"cutoff": row.cutoff, "revision": row.revision}

    def capture(self, tx, session):
        snapshot = self.assembly.completion_snapshot(tx, session)
        if not snapshot:
            return
        self._capture(tx, snapshot)

    @staticmethod
    def _capture(tx, snapshot):
        cutoff = tx.get(ReportSettings, 1)
        values = dict(
            snapshot,
            id=uuid4(),
            report_day=day_of(snapshot["finished_at"], cutoff.cutoff if cutoff else "18:00"),
        )
        stored = tx.execute(
            insert(ShipmentCompletion).values(**values).on_conflict_do_nothing(index_elements=["session_id"])
        )

        if stored.rowcount:
            tx.add(
                AuditEvent(
                    kind="assembly_completed",
                    actor_id=snapshot["actor_id"],
                    subject_id=snapshot["session_id"],
                    details={
                        "account_id": str(snapshot["account_id"]),
                        "shipment_id": str(snapshot["shipment_id"]),
                        "posting_number": snapshot["posting_number"],
                        "message": "Сборка завершена",
                    },
                )
            )

    def schedule(self):
        with self.db.transaction() as tx:
            enqueue(tx, "reports.backfill", "reports.backfill:" + datetime.now(UTC).date().isoformat())

    def perform(self, job):
        try:
            with self.db.transaction() as tx:
                Queue.owned(tx, job)
                known = set(tx.scalars(select(ShipmentCompletion.session_id)))
                rows = self.assembly.completed_history(tx, known, limit=100)
                for row in rows:
                    self._capture(tx, row)
                Queue.finish_in(tx, job)
                if len(rows) == 100:
                    enqueue(tx, "reports.backfill", "reports.backfill:" + str(uuid4()))
        except Exception as error:
            logging.warning("reports.backfill delayed; job=%s; type=%s", job.id, type(error).__name__)
            Queue(self.db).finish(job, retry=True)

    def listing(self, actor, *, day=None, account_id=None, page=1, size=50):
        actor.require("reports")
        if not 1 <= page <= 10000:
            raise DomainError("Проверьте номер страницы")
        with self.db.transaction(actor) as tx:
            cfg = tx.get(ReportSettings, 1)
            cutoff = cfg.cutoff if cfg else "18:00"
            current = day_of(datetime.now(UTC), cutoff)
            chosen = day or current
            conditions = [ShipmentCompletion.report_day == chosen]
            if account_id:
                conditions.append(ShipmentCompletion.account_id == account_id)
            total = tx.scalar(select(func.count()).select_from(ShipmentCompletion).where(*conditions))
            rows = list(
                tx.scalars(
                    select(ShipmentCompletion)
                    .where(*conditions)
                    .order_by(ShipmentCompletion.finished_at.desc(), ShipmentCompletion.id)
                    .offset((page - 1) * size)
                    .limit(size)
                )
            )
            actors = self.identity.actor_labels(tx, {r.actor_id for r in rows})
            states = self.orders.report_states(tx, [r.shipment_id for r in rows])
            completion_states = self.assembly.completion_states(tx, [r.session_id for r in rows])
            days = list(
                tx.scalars(
                    select(ShipmentCompletion.report_day)
                    .distinct()
                    .order_by(ShipmentCompletion.report_day.desc())
                    .limit(120)
                )
            )
            items = [
                {
                    "id": str(r.id),
                    "session_id": str(r.session_id),
                    "shipment_id": str(r.shipment_id),
                    "posting_number": r.posting_number,
                    "account_id": str(r.account_id),
                    "account_title": r.account_title,
                    "marketplace": r.marketplace,
                    "warehouse": r.warehouse,
                    "finished_at": r.finished_at,
                    "items": r.items,
                    "quantity": sum(item["quantity"] for item in r.items),
                    "actor": actors.get(r.actor_id, "—"),
                    "state": states.get(r.shipment_id, "unknown"),
                    "cancelled": completion_states.get(r.session_id) == "cancelled",
                }
                for r in rows
            ]
            return {
                "items": items,
                "total": total,
                "page": page,
                "pages": max(1, (total + size - 1) // size),
                "day": chosen.isoformat(),
                "closed": chosen < current,
                "days": [d.isoformat() for d in days],
                "cutoff": cutoff,
            }

    def csv(self, actor, *, day=None, account_id=None):
        actor.require("export")
        output = io.StringIO(newline="")
        writer = csv.writer(output, delimiter=";")
        writer.writerow(
            [
                "Отправление",
                "Кабинет",
                "Склад",
                "Товар",
                "Артикул",
                "Количество",
                "Сборщик",
                "Завершено МСК",
                "Сборка",
                "Статус площадки",
            ]
        )
        for page in range(1, 10001):
            result = self.listing(actor, day=day, account_id=account_id, page=page)
            for row in result["items"]:
                for item in row["items"]:
                    writer.writerow(
                        [
                            csv_value(v)
                            for v in [
                                row["posting_number"],
                                row["account_title"],
                                row["warehouse"],
                                item["name"],
                                item.get("article"),
                                item["quantity"],
                                row["actor"],
                                row["finished_at"].astimezone(MSK).isoformat(timespec="seconds"),
                                "Отменена" if row["cancelled"] else "Завершена",
                                row["state"],
                            ]
                        ]
                    )
            if page >= result["pages"]:
                break
        return ("\ufeff" + output.getvalue()).encode("utf-8")

    def logs(self, actor, *, account_id=None, kind="", query="", page=1, size=50):
        actor.require("logs")
        if len(query) > 256 or len(kind) > 80 or not 1 <= page <= 10000:
            raise DomainError("Проверьте фильтры журнала")
        with self.db.transaction(actor) as tx:
            business_events = AuditEvent.kind.not_in(TECHNICAL_EVENTS)
            conditions = [business_events]
            if actor.warehouse_ids is not None:
                conditions.append(
                    AuditEvent.details["shipment_id"].astext.in_(self.orders.visible_shipment_ids(account_id))
                )
            if actor.account_ids is not None:
                # Events without trustworthy account provenance stay with unrestricted users.
                conditions.append(
                    AuditEvent.details["account_id"].astext.in_([str(a) for a in actor.account_ids])
                )
            if account_id:
                conditions.append(
                    or_(
                        AuditEvent.details["account_id"].astext == str(account_id),
                        AuditEvent.details["shipment_id"].astext.in_(
                            [
                                str(sid)
                                for sid in self.orders.report_matching_shipments(tx, account_id=account_id)
                            ]
                        ),
                    )
                )
            if kind:
                conditions.append(AuditEvent.kind == kind)
            if query:
                escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                conditions.append(
                    or_(
                        AuditEvent.details["message"].astext.ilike("%" + escaped + "%", escape="\\"),
                        AuditEvent.details["shipment_id"].astext == query,
                        AuditEvent.details["posting_number"].astext == query,
                        AuditEvent.details["scanned_code"].astext == query,
                        AuditEvent.details["shipment_id"].astext.in_(
                            [
                                str(sid)
                                for sid in self.orders.report_matching_shipments(
                                    tx, query=query, account_id=account_id
                                )
                            ]
                        ),
                        AuditEvent.subject_id.cast(String) == query,
                    )
                )
            rows = list(
                tx.scalars(
                    select(AuditEvent)
                    .where(*conditions)
                    .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
                    .offset((page - 1) * size)
                    .limit(size)
                )
            )
            total = tx.scalar(select(func.count()).select_from(AuditEvent).where(*conditions))
            names = self.identity.actor_labels(tx, {r.actor_id for r in rows if r.actor_id})
            result = [
                {
                    "id": str(r.id),
                    "at": r.created_at,
                    "kind": r.kind,
                    "ok": _journal_success(r),
                    "actor": names.get(r.actor_id, "Система"),
                    "message": r.details.get("message") or r.details.get("reason") or "",
                    "account_id": r.details.get("account_id"),
                    "shipment_id": r.details.get("shipment_id"),
                    "posting_number": r.details.get("posting_number"),
                    "scanned_code": r.details.get("scanned_code"),
                    "subject_id": str(r.subject_id) if r.subject_id else None,
                }
                for r in rows
            ]
            ids = []
            for row in result:
                try:
                    if row["shipment_id"]:
                        ids.append(UUID(row["shipment_id"]))
                except ValueError:
                    pass
            labels = self.orders.report_labels(tx, ids)
            for row in result:
                if not row["posting_number"] and row["shipment_id"]:
                    try:
                        row["posting_number"] = labels.get(UUID(row["shipment_id"]))
                    except ValueError:
                        pass
            kinds = list(
                tx.scalars(
                    select(AuditEvent.kind).where(business_events).distinct().order_by(AuditEvent.kind)
                )
            )
            return {
                "items": result,
                "total": total,
                "page": page,
                "pages": max(1, (total + size - 1) // size),
                "kinds": kinds,
            }
