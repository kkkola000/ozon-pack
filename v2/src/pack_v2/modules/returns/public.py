"""Return observations, immutable trip acts and revision-fenced local marking releases."""

import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError

from pack_v2.infrastructure.jobs import LeaseLost, Queue, enqueue
from pack_v2.infrastructure.models import AuditEvent, Job
from pack_v2.integrations.public import AccountSync, ReadError
from pack_v2.integrations.reading import ExternalReference
from pack_v2.modules.identity.public import Identity
from pack_v2.shared.errors import Conflict, DomainError, NotFound

from .models import ReturnAct, ReturnActLine, ReturnCommand, ReturnRecord, ReturnRelease, ReturnSync


class Returns:
    def command_result(self, actor, command_id):
        actor.require("returns")
        with self.db.transaction() as tx:
            command = tx.get(ReturnCommand, (actor.id, command_id))
            if not command:
                raise NotFound("Запрос ещё не сохранён")
            result = command.result
        return dict(result, act=self.detail(actor, UUID(result["act_id"])))

    def __init__(self, db, connections, orders, catalog, marking, instances, readiness, assembly):
        self.db, self.connections, self.orders, self.catalog = db, connections, orders, catalog
        self.marking, self.instances, self.readiness, self.assembly = marking, instances, readiness, assembly
        self.sync = AccountSync(
            db,
            connections,
            ReturnSync,
            kind="returns.sync",
            dataset="returns",
            section="returns",
            complete=self._complete,
            context_values=lambda run: {
                "since": datetime.now(UTC) - timedelta(days=30),
                "until": datetime.now(UTC),
            },
        )

    def accounts(self, actor, account_id=None, *, section="returns", active=False):
        actor.require(section)
        values = {
            a.id: a
            for a in self.connections.account_labels(actor, section=section)
            if (not active or a.active) and a.marketplace in ("ozon", "yandex", "avito")
        }
        if account_id and account_id not in values:
            raise NotFound("Кабинет не найден")
        return values

    def request_sync(self, actor, account_id=None):
        accounts = self.accounts(actor, account_id, active=True)
        ids, errors = [], []
        for aid in [account_id] if account_id else accounts:
            try:
                ids.append(str(self.sync._enqueue(aid, actor.id)))
            except DomainError as error:
                errors.append(str(error))
        return {"run_ids": ids, "errors": errors}

    def schedule(self, minutes):
        self.sync.schedule(minutes)

    def perform(self, job):
        if job.kind == "returns.release":
            return self._release(job)

        def process(context, reader):
            for page in reader.iter_returns(context.values["since"], context.values["until"]):
                context.page(page, lambda tx, run, items: self._store(tx, run, items))

        self.sync.perform(job, process)

    @staticmethod
    def _complete(tx, run):
        changed = tx.execute(
            update(ReturnRecord)
            .where(
                ReturnRecord.account_id == run.account_id,
                ReturnRecord.state == "pickup",
                ReturnRecord.last_run_id != run.id,
            )
            .values(state="unknown", status_label="Статус не подтверждён. Требуется сверка")
        )
        if changed.rowcount:
            tx.add(
                AuditEvent(
                    kind="returns_missing",
                    subject_id=run.id,
                    details={
                        "account_id": str(run.account_id),
                        "message": "Часть возвратов не найдена в актуальной выдаче. Факт получения не установлен",
                    },
                )
            )

    def _store(self, tx, run, snapshots):
        groups = {
            f"{i}:{n}": tuple(ExternalReference(k, v) for k, v in item["references"])
            for i, snapshot in enumerate(snapshots)
            for n, item in enumerate(snapshot.items)
        }
        matches = self.catalog.match_offers(tx, run.account_id, groups)
        cards = self.catalog.packing_cards(tx, {m.offer_id for m in matches.values() if m.offer_id})
        for i, snapshot in enumerate(snapshots):
            row = tx.scalar(
                select(ReturnRecord)
                .where(
                    ReturnRecord.account_id == run.account_id, ReturnRecord.external_id == snapshot.source_id
                )
                .with_for_update()
            )
            if row is None:
                row = ReturnRecord(account_id=run.account_id, external_id=snapshot.source_id)
                tx.add(row)
            elif row.observed_at > snapshot.observed_at:
                continue
            elif (
                row.external_order_id
                and snapshot.external_order_id
                and row.external_order_id != snapshot.external_order_id
            ):
                raise ReadError("invalid_response", marketplace=snapshot.source.marketplace)
            items = []
            for n, item in enumerate(snapshot.items):
                match = matches[f"{i}:{n}"]
                card = cards.get(match.offer_id)
                items.append(
                    dict(
                        item,
                        offer_id=str(match.offer_id) if match.offer_id else None,
                        name=card["card"].name if card else item["name"],
                        article=card["card"].article if card else item["article"],
                        image_url=card["card"].image_url if card else None,
                        codes=list(card["codes"]) if card else [],
                    )
                )
            with tx.no_autoflush:
                row.order_id, row.shipment_id = self.orders.return_link(
                    tx,
                    run.account_id,
                    snapshot.posting_number,
                    snapshot.external_order_id,
                    snapshot.order_number,
                )
            for key in (
                "posting_number",
                "order_number",
                "external_order_id",
                "campaign_id",
                "source_status",
                "status_label",
                "state",
                "place",
                "reason",
                "pickup_until",
                "observed_at",
            ):
                setattr(row, key, getattr(snapshot, key))
            row.items, row.barcodes, row.last_run_id = items, list(snapshot.barcodes), run.id
            if snapshot.received_at is not None:
                row.received_at = min(snapshot.received_at, snapshot.observed_at)
            # Absence from an API page or a changed status never implies receipt or releases a code.
        tx.flush()

    def listing(self, actor, *, account_id=None, state="pickup", query="", page=1):
        accounts = self.accounts(actor, account_id)
        if (
            state not in ("all", "pickup", "received", "transit", "unknown", "closed")
            or not 1 <= page <= 10000
        ):
            raise DomainError("Проверьте фильтры возвратов")
        with self.db.transaction() as tx:
            conditions = [ReturnRecord.account_id.in_([account_id] if account_id else accounts)]
            if state != "all":
                conditions.append(ReturnRecord.state == state)
            if query:
                escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                conditions.append(
                    or_(
                        ReturnRecord.external_id.ilike("%" + escaped + "%", escape="\\"),
                        ReturnRecord.posting_number.ilike("%" + escaped + "%", escape="\\"),
                        ReturnRecord.external_order_id.ilike("%" + escaped + "%", escape="\\"),
                        ReturnRecord.order_number.ilike("%" + escaped + "%", escape="\\"),
                        ReturnRecord.barcodes.contains([query]),
                    )
                )
            total = tx.scalar(select(func.count()).select_from(ReturnRecord).where(*conditions))
            rows = tx.scalars(
                select(ReturnRecord)
                .where(*conditions)
                .order_by(
                    ReturnRecord.pickup_until.asc().nulls_last(),
                    ReturnRecord.received_at.desc().nulls_last(),
                    ReturnRecord.id,
                )
                .offset((page - 1) * 50)
                .limit(50)
            )
            return {
                "items": [self._record(r, accounts) for r in rows],
                "total": total,
                "page": page,
                "pages": max(1, (total + 49) // 50),
            }

    @staticmethod
    def _record(row, accounts):
        return {
            "id": str(row.id),
            "external_id": row.external_id,
            "posting_number": row.posting_number or row.external_order_id or row.order_number or "—",
            "account_id": str(row.account_id),
            "account_title": accounts[row.account_id].title,
            "marketplace": accounts[row.account_id].marketplace,
            "state": row.state,
            "status_label": row.status_label,
            "items": row.items,
            "place": row.place,
            "reason": row.reason,
            "received_at": row.received_at,
            "pickup_until": row.pickup_until,
            "act_id": str(row.act_id) if row.act_id else None,
            "linked": row.order_id is not None,
        }

    def acts(self, actor, *, confirmed=False, account_id=None, section="returns"):
        accounts = self.accounts(actor, account_id, section=section)
        with self.db.transaction() as tx:
            rows = tx.scalars(
                select(ReturnAct)
                .where(
                    ReturnAct.account_id.in_([account_id] if account_id else accounts),
                    ReturnAct.confirmed_at.is_not(None) if confirmed else ReturnAct.confirmed_at.is_(None),
                )
                .order_by(ReturnAct.created_at.desc())
                .limit(200)
            )
            return [self._act(tx, row, accounts, details=False) for row in rows]

    def act_history(self, actor, *, account_id=None, day=None, page=1):
        accounts = self.accounts(actor, account_id, section="reports")
        if not 1 <= page <= 10000:
            raise DomainError("Проверьте страницу актов")
        with self.db.transaction() as tx:
            conditions = [
                ReturnAct.account_id.in_([account_id] if account_id else accounts),
                ReturnAct.confirmed_at.is_not(None),
            ]
            if day:
                conditions.append(ReturnAct.received_day == day)
            total = tx.scalar(select(func.count()).select_from(ReturnAct).where(*conditions))
            rows = list(
                tx.scalars(
                    select(ReturnAct)
                    .where(*conditions)
                    .order_by(ReturnAct.confirmed_at.desc(), ReturnAct.id)
                    .offset((page - 1) * 50)
                    .limit(50)
                )
            )
            counts = {
                aid: count
                for aid, count in tx.execute(
                    select(ReturnActLine.act_id, func.count())
                    .where(ReturnActLine.act_id.in_([row.id for row in rows]))
                    .group_by(ReturnActLine.act_id)
                )
            }
            return {
                "items": [
                    {
                        "id": str(row.id),
                        "sequence": row.sequence,
                        "day": row.received_day.isoformat(),
                        "account_title": accounts[row.account_id].title,
                        "total": counts.get(row.id, 0),
                        "confirmed_at": row.confirmed_at,
                    }
                    for row in rows
                ],
                "total": total,
                "page": page,
                "pages": max(1, (total + 49) // 50),
            }

    def _act(self, tx, row, accounts, *, details=True):
        lines = list(
            tx.scalars(
                select(ReturnActLine)
                .where(ReturnActLine.act_id == row.id)
                .order_by(ReturnActLine.created_at, ReturnActLine.id)
            )
        )
        releases = list(tx.scalars(select(ReturnRelease).where(ReturnRelease.act_id == row.id)))
        jobs = {j.id: j for j in tx.scalars(select(Job).where(Job.id.in_([r.job_id for r in releases])))}
        names = Identity.actor_labels(
            tx, {row.created_by, row.confirmed_by, *[line.marked_by for line in lines]} - {None}
        )
        result = {
            "created_by": names.get(row.created_by, "—"),
            "confirmed_by": names.get(row.confirmed_by, "—"),
            "id": str(row.id),
            "account_id": str(row.account_id),
            "account_title": accounts[row.account_id].title,
            "day": row.received_day.isoformat(),
            "sequence": row.sequence,
            "revision": row.revision,
            "created_at": row.created_at,
            "confirmed_at": row.confirmed_at,
            "total": len(lines),
            "marked": sum(bool(line.decision) for line in lines),
            "unlinked": tx.scalar(
                select(func.count())
                .select_from(ReturnRecord)
                .where(ReturnRecord.act_id == row.id, ReturnRecord.order_id.is_(None))
            ),
            "can_confirm": bool(lines) and all(line.decision for line in lines) and not row.confirmed_at,
            "releases": [
                {
                    "id": str(r.id),
                    "status": "failed"
                    if jobs[r.job_id].status == "failed" and r.status != "applied"
                    else r.status,
                    "error": r.error,
                    "order_id": str(r.order_id),
                }
                for r in releases
            ],
        }
        if details:
            result["lines"] = [
                {
                    "id": str(line.id),
                    "return_id": str(line.return_id),
                    "name": line.name,
                    "article": line.article,
                    "quantity": line.quantity,
                    "scanned": line.scanned,
                    "decision": line.decision,
                    "note": line.note,
                    "posting_number": line.posting_number,
                    "marked_at": line.marked_at,
                    "marked_by": names.get(line.marked_by, ""),
                }
                for line in lines
            ]
        return result

    def detail(self, actor, act_id, *, section="returns"):
        accounts = self.accounts(actor, section=section)
        with self.db.transaction() as tx:
            row = tx.get(ReturnAct, act_id)
            if not row or row.account_id not in accounts or section == "reports" and not row.confirmed_at:
                raise NotFound("Акт не найден")
            return self._act(tx, row, accounts)

    def create_act(self, actor, command_id, account_id, day, return_ids):
        self.accounts(actor, account_id, active=True)
        if day > datetime.now(ZoneInfo("Europe/Moscow")).date():
            raise DomainError("Дата получения не может быть в будущем")
        if not return_ids or len(return_ids) > 500 or len(set(return_ids)) != len(return_ids):
            raise DomainError("Выберите от 1 до 500 разных возвратов")

        def create(tx):
            self.connections.archive_account_lock(tx, account_id)
            rows = list(
                tx.scalars(
                    select(ReturnRecord)
                    .where(ReturnRecord.id.in_(return_ids), ReturnRecord.account_id == account_id)
                    .order_by(ReturnRecord.id)
                    .with_for_update()
                )
            )
            if len(rows) != len(return_ids) or any(
                r.act_id or r.state not in ("received", "pickup") for r in rows
            ):
                raise Conflict("Часть возвратов уже в акте или недоступна для приёмки. Обновите список")
            sequence = (
                tx.scalar(
                    select(func.max(ReturnAct.sequence)).where(
                        ReturnAct.account_id == account_id, ReturnAct.received_day == day
                    )
                )
                or 0
            ) + 1
            act = ReturnAct(
                id=uuid4(), account_id=account_id, received_day=day, sequence=sequence, created_by=actor.id
            )
            tx.add(act)
            tx.flush()
            order_ids = set()
            for row in rows:
                if not row.order_id:
                    row.order_id, row.shipment_id = self.orders.return_link(
                        tx, account_id, row.posting_number, row.external_order_id, row.order_number
                    )
                row.act_id = act.id
                if row.order_id:
                    order_ids.add(row.order_id)
                for item in row.items:
                    tx.add(
                        ReturnActLine(
                            account_id=account_id,
                            act_id=act.id,
                            return_id=row.id,
                            source_line_id=item["id"],
                            name=item["name"],
                            article=item["article"],
                            quantity=item["quantity"],
                            references=[["barcode", c] for c in item.get("codes", [])] + item["references"],
                            posting_number=row.posting_number
                            or row.external_order_id
                            or row.order_number
                            or row.external_id,
                        )
                    )
            for order_id in sorted(order_ids):
                snapshots = self.marking.capture_return(tx, account_id, order_id)
                if snapshots:
                    key = uuid4()
                    job_id = enqueue(
                        tx, "returns.release", "returns.release:" + str(key), {"release_id": str(key)}
                    )
                    tx.get(Job, job_id).max_attempts = 30
                    tx.add(
                        ReturnRelease(
                            id=key,
                            account_id=account_id,
                            act_id=act.id,
                            order_id=order_id,
                            actor_id=actor.id,
                            bindings=snapshots,
                            job_id=job_id,
                        )
                    )
            tx.add(
                AuditEvent(
                    kind="return_act_created",
                    actor_id=actor.id,
                    subject_id=act.id,
                    details={
                        "account_id": str(account_id),
                        "message": f"Акт №{sequence} за {day}: возвратов {len(rows)}",
                    },
                )
            )
            tx.flush()
            return act.id, {"ok": True, "act_id": str(act.id)}

        result = self._execute(
            actor,
            command_id,
            "create",
            {"account_id": str(account_id), "day": str(day), "ids": sorted(map(str, return_ids))},
            create,
        )
        return dict(result, act=self.detail(actor, UUID(result["act_id"])))

    def _execute(self, actor, command_id, action, payload, callback):
        actor.require("returns")
        fingerprint = hashlib.sha256(json.dumps([action, payload], sort_keys=True).encode()).hexdigest()
        with self.db.transaction() as tx:
            # Serialize the same operator's idempotency keys without storing scanned codes in plaintext.
            from sqlalchemy import text

            tx.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": int.from_bytes(actor.id.bytes[:8], "big", signed=True)},
            )
            old = tx.get(ReturnCommand, (actor.id, command_id))
            if old:
                if old.fingerprint != fingerprint:
                    raise Conflict("ID запроса уже использован")
                return old.result
            act_id, result = callback(tx)
            tx.add(
                ReturnCommand(
                    user_id=actor.id,
                    command_id=command_id,
                    fingerprint=fingerprint,
                    act_id=act_id,
                    result=result,
                )
            )
            return result

    def change(
        self, actor, command_id, act_id, revision, *, action, line_id=None, decision="", note="", code=""
    ):
        self.accounts(actor)
        try:
            code.encode("utf-8")
            note.encode("utf-8")
        except UnicodeError:
            raise DomainError("Проверьте символы кода и комментария") from None
        if "\x00" in note:
            raise DomainError("В комментарии есть недопустимый символ")
        if action not in ("mark", "scan", "confirm") or decision not in ("", "accepted", "rejected"):
            raise DomainError("Проверьте действие и отметку")

        def apply(tx):
            act = tx.get(ReturnAct, act_id, with_for_update=True)
            if not act:
                raise NotFound("Акт не найден")
            if act.confirmed_at:
                raise Conflict("Подтверждённый акт изменять нельзя")
            if act.revision != revision:
                raise Conflict("Акт изменился. Обновите страницу")
            lines = list(
                tx.scalars(
                    select(ReturnActLine).where(ReturnActLine.act_id == act.id).order_by(ReturnActLine.id)
                )
            )
            message = "Отметка сохранена"
            if action == "confirm":
                if not lines or any(not line.decision for line in lines):
                    raise Conflict("Поставьте отметку по каждой строке")
                act.confirmed_at, act.confirmed_by = datetime.now(UTC), actor.id
                message = "Акт подтверждён"
            else:
                line = next((line for line in lines if line.id == line_id), None)
                if action == "scan":
                    barcode = code.rstrip("\r\n")
                    if not barcode or len(barcode) > 4096:
                        raise DomainError("Проверьте сканируемый код")
                    candidates = [
                        line
                        for line in lines
                        if line.scanned < line.quantity
                        and line.decision != "rejected"
                        and any(value == barcode for _, value in line.references)
                    ]
                    if not candidates:
                        raise Conflict("Товар не найден в акте или уже полностью принят")
                    line = candidates[0]
                    line.scanned += 1
                    if line.scanned == line.quantity:
                        line.decision = "accepted"
                    message = "Товар принят" if line.decision else "Единица товара принята"
                elif not line:
                    raise NotFound("Строка акта не найдена")
                else:
                    if decision == "rejected" and not note.strip():
                        raise DomainError("Укажите причину, почему возврат не принят")
                    line.decision, line.note = decision, note.strip()
                    line.scanned = line.quantity if decision == "accepted" else 0
                line.marked_at, line.marked_by = datetime.now(UTC), actor.id
            act.revision += 1
            tx.add(
                AuditEvent(
                    kind="return_act_" + action,
                    actor_id=actor.id,
                    subject_id=act.id,
                    details={"account_id": str(act.account_id), "message": message},
                )
            )
            return act.id, {"ok": True, "act_id": str(act.id), "message": message}

        result = self._execute(
            actor,
            command_id,
            action,
            {
                "act_id": str(act_id),
                "revision": revision,
                "line_id": str(line_id),
                "decision": decision,
                "note": note,
                "code_hash": hashlib.sha256(code.encode()).hexdigest(),
            },
            apply,
        )
        return dict(result, act=self.detail(actor, act_id))

    def retry_release(self, actor, act_id):
        actor.require("returns")
        with self.db.transaction() as tx:
            act = tx.get(ReturnAct, act_id, with_for_update=True)
            if not act:
                raise NotFound("Акт не найден")
            for row in tx.scalars(
                select(ReturnRelease)
                .where(ReturnRelease.act_id == act_id, ReturnRelease.status != "applied")
                .with_for_update()
            ):
                old = tx.get(Job, row.job_id)
                if old.status == "failed":
                    row.job_id = enqueue(
                        tx,
                        "returns.release",
                        "returns.release:" + str(row.id) + ":" + str(uuid4()),
                        {"release_id": str(row.id)},
                    )
                    tx.get(Job, row.job_id).max_attempts = 30
                    row.status, row.error = "pending", None
        return self.detail(actor, act_id)

    def _release(self, job):
        try:
            with self.db.transaction() as tx:
                Queue.owned(tx, job)
                row = tx.scalar(
                    select(ReturnRelease)
                    .where(
                        ReturnRelease.id == UUID(job.payload["release_id"]), ReturnRelease.job_id == job.id
                    )
                    .with_for_update()
                )
                if not row or row.status == "applied":
                    Queue.finish_in(tx, job)
                    return
                shipments = self.orders.return_order_lock(tx, row.account_id, row.order_id)
                self.assembly.guard_return(tx, row.order_id)
                for shipment in shipments:
                    self.instances.guard_marking_release(tx, shipment)
                    self.readiness.guard_marking_release(tx, shipment)
                for binding in row.bindings:
                    unit = self.marking.release_return(
                        tx, row.account_id, row.order_id, binding, row.act_id, row.actor_id
                    )
                    if unit:
                        self.instances.marking_released(tx, unit)
                row.status, row.error = "applied", None
                Queue.finish_in(tx, job)
        except Conflict as error:
            with self.db.transaction() as tx:
                Queue.owned(tx, job)
                row = tx.scalar(select(ReturnRelease).where(ReturnRelease.job_id == job.id).with_for_update())
                if row:
                    row.error = str(error)
                Queue.finish_in(tx, job, retry=True, retry_at=datetime.now(UTC) + timedelta(seconds=30))
        except LeaseLost:
            return
        except (SQLAlchemyError, DomainError):
            Queue(self.db).finish(job, retry=True)
        except Exception as error:
            logging.warning("returns.release failed; job=%s; type=%s", job.id, type(error).__name__)
            Queue(self.db).finish(job, failed=True)
