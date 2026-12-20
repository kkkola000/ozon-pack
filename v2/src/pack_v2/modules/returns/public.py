"""Return observations, immutable trip acts and revision-fenced local marking releases."""

import hashlib
import json
import logging
import re
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import Date, func, or_, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from pack_v2.infrastructure.error_events import record_error
from pack_v2.infrastructure.jobs import LeaseLost, Queue, enqueue
from pack_v2.infrastructure.models import AuditEvent, Job
from pack_v2.integrations.contracts import MARKET_TITLES
from pack_v2.integrations.public import AccountSync, ReadError
from pack_v2.integrations.reading import ExternalReference
from pack_v2.modules.identity.public import Identity
from pack_v2.shared import gs1
from pack_v2.shared.document_basis import document_basis
from pack_v2.shared.errors import Conflict, DomainError, NotFound

from .models import (
    ReturnAct,
    ReturnActCounter,
    ReturnActLine,
    ReturnCommand,
    ReturnRecord,
    ReturnRelease,
    ReturnSettings,
    ReturnSync,
)


class ReturnBarcodeMismatch(Conflict):
    """A scoped product scan matches none of the items in the open return."""


class Returns:
    @staticmethod
    def import_settings(tx, values):
        pickup = [
            v.strip()
            for v in (values.get("returns_ready_statuses") or "ArrivedAtReturnPlace").split(",")
            if v.strip()
        ]
        received = [
            v.strip()
            for v in (values.get("returns_received_statuses") or "ReceivedBySeller").split(",")
            if v.strip()
        ]
        days = int(values.get("returns_received_days") or "7")
        if (
            not 1 <= days <= 365
            or set(pickup) & set(received)
            or any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,99}", v) for v in pickup + received)
            or not 1 <= len(pickup) <= 10
            or not 1 <= len(received) <= 10
        ):
            raise DomainError("Некорректные настройки возвратов основной панели")
        row = tx.get(ReturnSettings, 1)
        if row is None:
            row = ReturnSettings(id=1, revision=0)
            tx.add(row)
        row.pickup_statuses, row.received_statuses, row.received_days = pickup, received, days
        row.revision += 1

    @staticmethod
    def _policy(tx):
        row = tx.get(ReturnSettings, 1)
        return {
            "revision": row.revision if row else 0,
            "received_days": row.received_days if row else 7,
            "pickup_statuses": row.pickup_statuses if row else ["ArrivedAtReturnPlace"],
            "received_statuses": row.received_statuses if row else ["ReceivedBySeller"],
        }

    def settings(self, actor):
        actor.require("settings")
        with self.db.transaction(actor) as tx:
            return self._policy(tx)

    def save_settings(self, actor, revision, received_days, pickup_statuses, received_statuses):
        actor.require("settings")
        if type(received_days) is not int or not 1 <= received_days <= 365:
            raise DomainError("Окно полученных возвратов — от 1 до 365 дней")
        for values in (pickup_statuses, received_statuses):
            if (
                not isinstance(values, list)
                or not 1 <= len(values) <= 10
                or len(set(values)) != len(values)
                or any(
                    not isinstance(v, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,99}", v)
                    for v in values
                )
            ):
                raise DomainError("Укажите от одного до десяти разных кодов статусов Ozon")
        if set(pickup_statuses) & set(received_statuses):
            raise DomainError("Статусы выдачи и получения не должны пересекаться")
        with self.db.transaction(actor) as tx:
            Identity.require_manager(tx, actor)
            tx.execute(text("SELECT pg_advisory_xact_lock(721047231)"))
            row = tx.get(ReturnSettings, 1, with_for_update=True)
            if revision != (row.revision if row else 0):
                raise Conflict("Настройки изменились. Обновите страницу")
            if row is None:
                row = ReturnSettings(id=1, revision=0)
                tx.add(row)
            row.received_days, row.pickup_statuses, row.received_statuses = (
                received_days,
                pickup_statuses,
                received_statuses,
            )
            row.revision += 1
            tx.add(
                AuditEvent(
                    kind="return_settings_saved",
                    actor_id=actor.id,
                    details={"revision": row.revision, "message": "Изменены статусы и окно возвратов Ozon"},
                )
            )
            tx.flush()
            return self._policy(tx)

    def command_result(self, actor, command_id):
        actor.require("returns")
        with self.db.transaction(actor) as tx:
            command = tx.get(ReturnCommand, (actor.id, command_id))
            if not command:
                raise NotFound("Запрос ещё не сохранён")
            result = command.result
        return dict(result, act=self.detail(actor, UUID(result["act_id"])))

    def __init__(self, db, connections, orders, catalog, marking, instances, readiness, assembly):
        self.db, self.connections, self.orders, self.catalog = db, connections, orders, catalog
        self.marking, self.instances, self.readiness, self.assembly = marking, instances, readiness, assembly
        options = dict(
            kind="returns.sync",
            dataset="returns",
            section="returns",
            complete=self._complete,
            begin=self._begin_sync,
            context_values=lambda run: {
                "since": datetime.now(UTC) - timedelta(days=30),
                "until": datetime.now(UTC),
                "day": run.day,
                "stream": run.stream,
            },
        )
        self._sync_options = options
        self.sync = AccountSync(db, connections, ReturnSync, **options, prepare_run=self._prepare_sync)
        self.pickup_sync = self._coordinator("pickup")
        self.received_sync = self._coordinator("received")

    def _coordinator(self, stream, day=None):
        def prepare(tx, source, automatic, now):
            self._prepare_sync(tx, source, automatic, now)
            return {"day": day, "stream": stream}

        def reuse(run):
            if run.day != day or run.stream != stream:
                raise Conflict("Уже загружается другой день. Дождитесь завершения загрузки")

        return AccountSync(
            self.db,
            self.connections,
            ReturnSync,
            **{**self._sync_options, "kind": "returns.sync_day" if day else "returns.sync"},
            prepare_run=prepare,
            validate_reuse=reuse,
            scope=lambda model: (
                model.day.is_not(None) if day else (model.day.is_(None) & (model.stream == stream))
            ),
        )

    @staticmethod
    def _retry_sync(tx, source, now):
        return tx.scalar(
            select(func.max(ReturnSync.retry_at)).where(
                ReturnSync.account_id == source.account_id,
                ReturnSync.credential_revision == source.credential_revision,
                ReturnSync.retry_at > now,
            )
        )

    def _prepare_sync(self, tx, source, automatic, now):
        if self._retry_sync(tx, source, now):
            raise Conflict("Площадка попросила повторить загрузку позже")
        return {}

    def _begin_sync(self, tx, run):
        source = self.connections.source_at_revision(tx, run.account_id, run.credential_revision)
        retry = self._retry_sync(tx, source, run.started_at)
        if retry:
            raise ReadError(
                "rate_limited",
                retry_after=(retry - run.started_at).total_seconds(),
                marketplace=source.marketplace,
            )

    def accounts(self, actor, account_id=None, *, section="returns", active=False):
        actor.require(section)
        values = {
            a.id: a
            for a in self.connections.account_labels(actor, section=section)
            if (not active or a.active) and a.marketplace in MARKET_TITLES
        }
        if account_id and account_id not in values:
            raise NotFound("Кабинет не найден")
        return values

    def request_sync(self, actor, account_id=None, *, day=None, stream="all"):
        accounts = self.accounts(actor, account_id, active=True)
        if day is not None and day > datetime.now(ZoneInfo("Europe/Moscow")).date():
            raise DomainError("Дата загрузки не может быть в будущем")
        if stream not in ("all", "pickup", "received"):
            raise DomainError("Проверьте вид загрузки возвратов")
        coordinator = self._coordinator(stream, None if stream == "pickup" else day)
        ids, errors = [], []
        for aid in [account_id] if account_id else accounts:
            if stream == "received" and accounts[aid].marketplace == "avito":
                if account_id or len(accounts) == 1:
                    errors.append(
                        "Авито не передаёт список полученных возвратов. Получение подтверждается в панели."
                    )
                continue
            try:
                ids.append(str(coordinator._enqueue(aid, actor.id)))
            except DomainError as error:
                errors.append(str(error))
        return {"run_ids": ids, "errors": errors}

    def schedule(self, minutes, *, pickup_minutes=None):
        if pickup_minutes is None:
            pickup_minutes = 30 if minutes else 0
        self.pickup_sync.schedule(pickup_minutes)
        self.received_sync.schedule(minutes, exclude_markets=("avito",))

    def perform(self, job):
        if job.kind == "returns.release":
            return self._release(job)

        def process(context, reader):
            with self.db.transaction() as tx:
                cfg = self._policy(tx)
            options = (
                {"pickup_statuses": cfg["pickup_statuses"], "received_statuses": cfg["received_statuses"]}
                if context.source.marketplace == "ozon"
                else {}
            )
            since = (
                context.values["until"] - timedelta(days=cfg["received_days"])
                if options
                else context.values["since"]
            )
            until = context.values["until"]
            if context.values["day"] is not None:
                zone = ZoneInfo("Europe/Moscow")
                since = datetime.combine(context.values["day"], time.min, zone)
                until = datetime.combine(context.values["day"], time.max, zone)
            stream = context.values["stream"]
            if context.source.marketplace in ("ozon", "yandex"):
                options["stream"] = stream
            for page in reader.iter_returns(since, until, **options):
                # WB offers one period report. Ozon only accepts one filter field per request.
                if stream != "all":
                    page = replace(page, items=tuple(item for item in page.items if item.state == stream))
                context.page(page, lambda tx, run, items: self._store(tx, run, items))

        self.sync.perform(job, process)

    def _complete(self, tx, run):
        if run.stream == "received":
            return
        # WB reports a bounded period, not the complete list of outstanding pickups.
        bounded = self.connections.account_label(tx, run.account_id).marketplace == "wildberries"
        changed = tx.execute(
            update(ReturnRecord)
            .where(
                ReturnRecord.account_id == run.account_id,
                ReturnRecord.state == "pickup",
                ReturnRecord.last_run_id != run.id,
                ReturnRecord.observed_at < run.started_at,
                ReturnRecord.pickup_until <= run.started_at if bounded else True,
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
            wb = snapshot.source.marketplace == "wildberries"
            for n, item in enumerate(snapshot.items):
                match = matches[f"{i}:{n}"]
                card = cards.get(match.offer_id)
                # A WB card may include every size. Only the returned variant is scannable.
                codes = (
                    [value for kind, value in item["references"] if kind == "wb_barcode"]
                    if wb
                    else (list(card["codes"]) if card else [])
                )
                items.append(
                    dict(
                        item,
                        offer_id=str(match.offer_id) if match.offer_id else None,
                        name=card["card"].name if card else item["name"],
                        article=card["card"].article if card else item["article"],
                        image_url=card["card"].image_url if card else None,
                        codes=codes,
                    )
                )
            with tx.no_autoflush:
                row.order_id, row.shipment_id = self.orders.return_link(
                    tx,
                    run.account_id,
                    snapshot.posting_number,
                    snapshot.external_order_id,
                    snapshot.order_number,
                    wb_items=items if wb else None,
                )
            for key in (
                "posting_number",
                "order_number",
                "external_order_id",
                "campaign_id",
                "source_status",
                "status_label",
                "place",
                "reason",
                "pickup_until",
                "observed_at",
            ):
                setattr(row, key, getattr(snapshot, key))
            row.state = "received" if row.received_at else snapshot.state
            row.items, row.barcodes, row.last_run_id = items, list(snapshot.barcodes), run.id
            if snapshot.received_at is not None:
                row.received_at = min(snapshot.received_at, snapshot.observed_at)
            # Absence from an API page or a changed status never implies receipt or releases a code.
        tx.flush()

    def listing(self, actor, *, account_id=None, state="pickup", query="", page=1, size=50):
        accounts = self.accounts(actor, account_id)
        if (
            state not in ("all", "pickup", "received", "transit", "unknown", "closed")
            or not 1 <= page <= 10000
        ):
            raise DomainError("Проверьте фильтры возвратов")
        with self.db.transaction(actor) as tx:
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
                .offset((page - 1) * size)
                .limit(size)
            ).all()
            codes = self._barcodes(tx, accounts, rows)
            return {
                "items": [dict(self._record(r, accounts), **codes[r.id]) for r in rows],
                "total": total,
                "page": page,
                "pages": max(1, (total + size - 1) // size),
            }

    def trip(self, actor, account_id=None):
        rows = []
        for page in range(1, 42):
            result = self.listing(actor, account_id=account_id, state="pickup", page=page)
            rows.extend(result["items"])
            if len(rows) > 2000:
                raise DomainError("Выберите кабинет: в листе более 2000 возвратов")
            if page >= result["pages"]:
                break
        return rows

    @staticmethod
    def _pickup_counts(tx, accounts):
        return dict(
            tx.execute(
                select(ReturnRecord.account_id, func.count())
                .where(ReturnRecord.account_id.in_(accounts), ReturnRecord.state == "pickup")
                .group_by(ReturnRecord.account_id)
            ).all()
        )

    def pickup_count(self, actor):
        accounts = self.accounts(actor)
        with self.db.transaction(actor) as tx:
            return sum(self._pickup_counts(tx, accounts).values())

    def workspace_counts(self, actor, day=None):
        day = day or datetime.now(ZoneInfo("Europe/Moscow")).date()
        accounts = self.accounts(actor)
        with self.db.transaction(actor) as tx:
            pickup = self._pickup_counts(tx, accounts)
            pending = dict(
                tx.execute(
                    select(ReturnAct.account_id, func.count())
                    .where(
                        ReturnAct.account_id.in_(accounts),
                        ReturnAct.confirmed_at.is_(None),
                        ReturnAct.voided_at.is_(None),
                    )
                    .group_by(ReturnAct.account_id)
                ).all()
            )
            received = dict(
                tx.execute(
                    select(ReturnRecord.account_id, func.count())
                    .where(
                        ReturnRecord.account_id.in_(
                            [aid for aid, account in accounts.items() if account.active]
                        ),
                        ReturnRecord.act_id.is_(None),
                        ReturnRecord.state == "received",
                        func.timezone("Europe/Moscow", ReturnRecord.received_at).cast(Date) == day,
                    )
                    .group_by(ReturnRecord.account_id)
                ).all()
            )
        formable = {aid: (count + 499) // 500 for aid, count in received.items()}
        return {
            "pickup": pickup,
            "received": received,
            "formable": formable,
            "pending": pending,
            "acceptance": {aid: formable.get(aid, 0) + pending.get(aid, 0) for aid in accounts},
        }

    def daily_preview(self, actor, day, account_id=None):
        accounts = self.accounts(actor, account_id)
        if day > datetime.now(ZoneInfo("Europe/Moscow")).date():
            raise DomainError("Дата получения не может быть в будущем")
        counts = self.workspace_counts(actor, day)
        selected = [account_id] if account_id else accounts
        return {
            "count": sum(counts["received"].get(aid, 0) for aid in selected),
            "accounts": sum(bool(counts["received"].get(aid)) for aid in selected),
            "acts": sum(counts["formable"].get(aid, 0) for aid in selected),
            "day": day.isoformat(),
            "counters": {key: sum(counts[key].values()) for key in ("pickup", "acceptance")},
            "account_counts": {
                key: {str(aid): count for aid, count in counts[key].items()}
                for key in ("pickup", "acceptance")
            },
        }

    def trip_pdf(self, actor, account_id=None):
        return self.trip_pdf_rows(self.trip(actor, account_id))

    def trip_snapshot(self, actor, account_id=None):
        rows = self.trip(actor, account_id)
        visible = [
            [
                r["posting_number"],
                r["account_title"],
                r["place"],
                r["pickup_until"],
                [[i["name"], i["quantity"]] for i in r["items"]],
            ]
            for r in rows
        ]
        return {"rows": rows, "basis": document_basis(visible)}

    @staticmethod
    def trip_pdf_rows(rows):
        from pack_v2.shared.pdf_table import document

        return document(
            "Лист получения возвратов",
            ["Отправление", "Кабинет / Пункт выдачи", "Товары", "Забрать до"],
            [
                [
                    r["posting_number"],
                    r["account_title"] + "\n" + (r["place"] or "—"),
                    "\n".join(i["name"] + " × " + str(i["quantity"]) for i in r["items"]),
                    r["pickup_until"].astimezone(ZoneInfo("Europe/Moscow")).strftime("%d.%m.%Y")
                    if r["pickup_until"]
                    else "—",
                ]
                for r in rows
            ],
            (35, 50, 75, 25),
        )

    def act_pdf(self, actor, act_id, *, section="returns"):
        return self.act_pdf_data(self.detail(actor, act_id, section=section))

    @staticmethod
    def act_pdf_data(act):
        from pack_v2.shared.pdf_table import document

        title = f"Акт №{act['sequence']} · {act['day']} · {act['account_title']}"
        if act["voided_at"]:
            title += " · Аннулирован"
        return document(
            title,
            ["Отправление", "Товар", "Кол-во / Принято", "Отметка / Комментарий"],
            [
                [
                    "\n".join(
                        filter(
                            None,
                            (
                                r["posting_number"],
                                r.get("shipment_barcode"),
                                r.get("return_barcode"),
                            ),
                        )
                    ),
                    r["name"] + "\n" + (r["article"] or ""),
                    f"{r['quantity']} / {r['scanned']}",
                    (
                        "Принят"
                        if r["decision"] == "accepted"
                        else "Не принят"
                        if r["decision"] == "rejected"
                        else "Не отмечен"
                    )
                    + "\n"
                    + (r["note"] or ""),
                ]
                for r in act["lines"]
            ],
            (35, 70, 25, 55),
        )

    @staticmethod
    def print_revision(tx, actor, act_id, *, section="returns"):
        actor.require(section)
        row = tx.get(ReturnAct, act_id, with_for_update=True)
        if row is None:
            raise NotFound("Акт не найден")
        return row.revision

    def receive(self, actor, record_id, observed_at):
        accounts = self.accounts(actor)
        with self.db.transaction(actor) as tx:
            row = tx.get(ReturnRecord, record_id, with_for_update=True)
            if row is None or row.account_id not in accounts:
                raise NotFound("Возврат не найден")
            if row.state == "received":
                return {"ok": True, "record": self._record(row, accounts)}
            if row.act_id or row.observed_at != observed_at or row.state not in ("unknown", "pickup"):
                raise Conflict("Возврат изменился. Обновите список перед подтверждением получения")
            row.state, row.received_at = "received", datetime.now(UTC)
            tx.add(
                AuditEvent(
                    kind="return_physically_received",
                    actor_id=actor.id,
                    subject_id=row.id,
                    details={
                        "account_id": str(row.account_id),
                        "message": "Получение возврата подтверждено сборщиком",
                    },
                )
            )
            return {"ok": True, "record": self._record(row, accounts)}

    def scan_return(self, actor, code, account_id=None, *, act_id=None):
        actor.require("returns")
        try:
            return self._scan_return(actor, code, account_id, act_id)
        except DomainError as error:
            record_error(
                self.db,
                "return_sticker_scan",
                {
                    "ok": False,
                    "message": str(error),
                    "account_id": str(account_id) if account_id else None,
                    "scanned_code": gs1.journal_barcode(code),
                },
                actor_id=actor.id,
            )
            raise

    def _scan_return(self, actor, code, account_id, act_id):
        code = code.rstrip("\r\n")
        if not code or len(code) > 4096 or "\x00" in code:
            raise DomainError("Проверьте сканируемый стикер возврата")
        accounts = self.accounts(actor, account_id)
        with self.db.transaction(actor) as tx:
            if act_id is not None:
                act = tx.get(ReturnAct, act_id)
                if not act or act.account_id not in accounts:
                    raise NotFound("Акт не найден")
                if act.confirmed_at or act.voided_at:
                    raise Conflict("Приёмка недоступна. Акт закрыт")
                account_id = act.account_id
            targets = self.orders.return_scan_targets(tx, code, [account_id] if account_id else accounts)
            linked = [
                (ReturnRecord.account_id == aid)
                & (
                    (ReturnRecord.shipment_id == shipment_id)
                    | (ReturnRecord.shipment_id.is_(None) & (ReturnRecord.order_id == order_id))
                )
                for aid, shipment_id, order_id in targets
            ]
            rows = list(
                tx.scalars(
                    select(ReturnRecord)
                    .where(
                        ReturnRecord.account_id.in_([account_id] if account_id else accounts),
                        ReturnRecord.act_id == act_id if act_id is not None else True,
                        or_(
                            ReturnRecord.barcodes.contains([code]),
                            ReturnRecord.external_id == code,
                            ReturnRecord.posting_number == code,
                            ReturnRecord.external_order_id == code,
                            ReturnRecord.order_number == code,
                            *linked,
                        ),
                    )
                    .limit(2)
                )
            )
            if not rows:
                if act_id is not None:
                    raise Conflict("Сначала отсканируйте штрихкод или стикер возврата из этого акта")
                if actor.warehouse_ids is not None:
                    raise Conflict("Возврат не найден или нет доступа к складу этого отправления")
                raise Conflict("По этому стикеру возврат не найден. Проверьте стикер и кабинет.")
            if len(rows) != 1:
                if act_id is not None:
                    raise Conflict("Найдено несколько возвратов. Отсканируйте стикер конкретного возврата")
                raise Conflict("Найдено несколько возвратов. Выберите кабинет и выполните поиск")
            row = rows[0]
            record = self._record(row, accounts)
            act = tx.get(ReturnAct, row.act_id) if row.act_id else None
            ok = bool(act and not act.confirmed_at and not act.voided_at)
            if not act and row.act_id:
                raise Conflict("Нет доступа ко всем складам акта")
            if not act:
                message = "Для возврата ещё не составлен акт"
            elif not ok:
                message = "Приёмка недоступна. Акт закрыт"
            else:
                message = "Возврат найден для приёмки"
            tx.add(
                AuditEvent(
                    kind="return_sticker_scan",
                    actor_id=actor.id,
                    subject_id=row.id,
                    details={
                        "ok": ok,
                        "account_id": str(row.account_id),
                        "posting_number": record["posting_number"],
                        "shipment_id": str(row.shipment_id) if row.shipment_id else None,
                        "message": message,
                        **({"scanned_code": gs1.journal_barcode(code)} if not ok else {}),
                    },
                )
            )
            return record

    def receipt(self, actor, act_id, return_id):
        act = self.detail(actor, act_id)
        lines = [line for line in act["lines"] if line["return_id"] == str(return_id)]
        if not lines:
            raise NotFound("Возврат не найден в акте")
        accounts = self.accounts(actor)
        with self.db.transaction(actor) as tx:
            row = tx.get(ReturnRecord, return_id)
            if row is None or row.act_id != act_id or row.account_id not in accounts:
                raise NotFound("Возврат не найден в акте")
            record = self._record(row, accounts)
        return {"act": act, "lines": lines, "record": record}

    def _barcodes(self, tx, accounts, records):
        labels = self.orders.return_label_barcodes(
            tx, accounts, {record.shipment_id for record in records if record.shipment_id}
        )
        codes = {}
        for record in records:
            # ReturnRecord.barcodes can also contain aliases for order and posting numbers.
            aliases = {
                record.posting_number,
                record.order_number,
                record.external_order_id,
                record.external_id,
            }
            if record.posting_number:
                aliases.add("WB-" + record.posting_number)
            label = labels.get(record.shipment_id)
            if label in aliases:
                label = None
            sticker = next((v for v in record.barcodes if v and v != label and v not in aliases), None)
            codes[record.id] = {"shipment_barcode": label, "return_barcode": sticker}
        return codes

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
            "observed_at": row.observed_at.isoformat(),
        }

    def acts(self, actor, *, confirmed=False, account_id=None, section="returns", page=None, size=50):
        accounts = self.accounts(actor, account_id, section=section)
        with self.db.transaction(actor) as tx:
            statement = (
                select(ReturnAct)
                .where(
                    ReturnAct.account_id.in_([account_id] if account_id else accounts),
                    ReturnAct.confirmed_at.is_not(None) if confirmed else ReturnAct.confirmed_at.is_(None),
                    ReturnAct.voided_at.is_(None),
                )
                .order_by(ReturnAct.created_at.desc(), ReturnAct.id)
            )
            if page is None:
                return [
                    self._act(tx, row, accounts, details=False) for row in tx.scalars(statement.limit(200))
                ]
            total = tx.scalar(select(func.count()).select_from(statement.order_by(None).subquery()))
            pages = max(1, (total + size - 1) // size)
            page = min(page, pages)
            rows = tx.scalars(statement.offset((page - 1) * size).limit(size))
            return dict(
                items=[self._act(tx, row, accounts, details=False) for row in rows],
                page=page,
                pages=pages,
                total=total,
            )

    def act_history(self, actor, *, account_id=None, day=None, page=1, size=50):
        accounts = self.accounts(actor, account_id, section="reports")
        if not 1 <= page <= 10000:
            raise DomainError("Проверьте страницу актов")
        with self.db.transaction(actor) as tx:
            conditions = [
                ReturnAct.account_id.in_([account_id] if account_id else accounts),
                ReturnAct.confirmed_at.is_not(None),
                ReturnAct.voided_at.is_(None),
            ]
            if day:
                conditions.append(ReturnAct.received_day == day)
            total = tx.scalar(select(func.count()).select_from(ReturnAct).where(*conditions))
            rows = list(
                tx.scalars(
                    select(ReturnAct)
                    .where(*conditions)
                    .order_by(ReturnAct.confirmed_at.desc(), ReturnAct.id)
                    .offset((page - 1) * size)
                    .limit(size)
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
                "pages": max(1, (total + size - 1) // size),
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
            "voided_at": row.voided_at,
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
            records = tx.scalars(
                select(ReturnRecord).where(
                    ReturnRecord.account_id == row.account_id,
                    ReturnRecord.id.in_({line.return_id for line in lines}),
                )
            ).all()
            codes = self._barcodes(tx, accounts, records)
            result["print_basis"] = document_basis([row.id, row.revision])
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
                    **codes.get(line.return_id, {}),
                    "marked_at": line.marked_at,
                    "marked_by": names.get(line.marked_by, ""),
                }
                for line in lines
            ]
        return result

    def detail(self, actor, act_id, *, section="returns"):
        accounts = self.accounts(actor, section=section)
        with self.db.transaction(actor) as tx:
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
            return self._create_act(tx, actor, account_id, day, return_ids)

        result = self._execute(
            actor,
            command_id,
            "create",
            {"account_id": str(account_id), "day": str(day), "ids": sorted(map(str, return_ids))},
            create,
        )
        return dict(result, act=self.detail(actor, UUID(result["act_id"])))

    def create_daily(self, actor, command_id, day, account_id=None):
        accounts = self.accounts(actor, account_id, active=True)
        if day > datetime.now(ZoneInfo("Europe/Moscow")).date():
            raise DomainError("Дата получения не может быть в будущем")

        def create(tx):
            ids = []
            for aid in sorted([account_id] if account_id else accounts):
                self.connections.archive_account_lock(tx, aid)
                rows = list(
                    tx.scalars(
                        select(ReturnRecord.id)
                        .where(
                            ReturnRecord.account_id == aid,
                            ReturnRecord.act_id.is_(None),
                            ReturnRecord.state == "received",
                            func.timezone("Europe/Moscow", ReturnRecord.received_at).cast(Date) == day,
                        )
                        .order_by(ReturnRecord.id)
                        .with_for_update()
                    )
                )
                for start in range(0, len(rows), 500):
                    act_id, _ = self._create_act(tx, actor, aid, day, rows[start : start + 500])
                    ids.append(str(act_id))
            if not ids:
                raise Conflict("За выбранную дату нет полученных возвратов без акта")
            return UUID(ids[0]), {"ok": True, "act_id": ids[0], "act_ids": ids}

        return self._execute(
            actor, command_id, "create_daily", {"day": str(day), "account_id": str(account_id)}, create
        )

    def _create_act(self, tx, actor, account_id, day, return_ids):
        account = self.connections.archive_account_lock(tx, account_id)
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
        # RLS hides other warehouses' acts. Allocate numbers across the entire account.
        from sqlalchemy.dialects.postgresql import insert

        sequence = tx.scalar(
            insert(ReturnActCounter)
            .values(account_id=account_id, received_day=day, last_number=1)
            .on_conflict_do_update(
                index_elements=["account_id", "received_day"],
                set_={"last_number": ReturnActCounter.last_number + 1},
            )
            .returning(ReturnActCounter.last_number)
        )
        act = ReturnAct(
            id=uuid4(),
            account_id=account_id,
            received_day=day,
            sequence=sequence,
            created_by=actor.id,
            member_ids=[r.id for r in rows],
        )
        tx.add(act)
        tx.flush()
        order_ids = set()
        wb = account.marketplace == "wildberries"
        for row in rows:
            if wb or not row.order_id:
                row.order_id, row.shipment_id = self.orders.return_link(
                    tx,
                    account_id,
                    row.posting_number,
                    row.external_order_id,
                    row.order_number,
                    wb_items=row.items if wb else None,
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
                        references=[["barcode", c] for c in item.get("codes", [])]
                        + ([] if wb else item["references"]),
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

    def _execute(self, actor, command_id, action, payload, callback, *, audit_context=None, scan_code=None):
        actor.require("returns")
        try:
            return self._execute_command(actor, command_id, action, payload, callback)
        except DomainError as error:
            record_error(
                self.db,
                f"return_act_{action}_failed",
                {
                    "account_id": payload.get("account_id"),
                    **(audit_context or {}),
                    "ok": False,
                    "message": str(error),
                    **({"scanned_code": gs1.journal_barcode(scan_code)} if scan_code is not None else {}),
                },
                actor_id=actor.id,
                subject_id=UUID(payload["act_id"]) if "act_id" in payload else None,
                command_id=command_id,
            )
            raise

    def _execute_command(self, actor, command_id, action, payload, callback):
        fingerprint = hashlib.sha256(json.dumps([action, payload], sort_keys=True).encode()).hexdigest()
        with self.db.transaction(actor) as tx:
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
        self,
        actor,
        command_id,
        act_id,
        revision,
        *,
        action,
        line_id=None,
        decision="",
        note="",
        code="",
        return_id=None,
    ):
        self.accounts(actor)
        try:
            code.encode("utf-8")
            note.encode("utf-8")
        except UnicodeError:
            raise DomainError("Проверьте символы кода и комментария") from None
        if "\x00" in note:
            raise DomainError("В комментарии есть недопустимый символ")
        if action not in ("mark", "scan", "confirm", "reopen", "void") or decision not in (
            "",
            "accepted",
            "rejected",
        ):
            raise DomainError("Проверьте действие и отметку")
        if action in ("reopen", "void") and actor.role != "owner":
            raise Conflict("Изменять историю актов может только владелец")

        audit_context = {}

        def apply(tx):
            act = tx.get(ReturnAct, act_id, with_for_update=True)
            if not act:
                raise NotFound("Акт не найден")
            audit_context["account_id"] = str(act.account_id)
            if act.voided_at:
                raise Conflict("Акт аннулирован. История приёмки и отвязки сохранена")
            if act.confirmed_at and action not in ("reopen", "void"):
                raise Conflict("Подтверждённый акт изменять нельзя")
            if act.revision != revision:
                raise Conflict("Акт изменился. Обновите страницу")
            lines = list(
                tx.scalars(
                    select(ReturnActLine).where(ReturnActLine.act_id == act.id).order_by(ReturnActLine.id)
                )
            )
            if action == "scan" and return_id is None:
                raise Conflict("Сначала отсканируйте штрихкод или стикер возврата из этого акта")
            scoped = lines if return_id is None else [line for line in lines if line.return_id == return_id]
            if return_id is not None and not scoped:
                raise NotFound("Возврат не найден в акте")
            if return_id is not None:
                audit_context["posting_number"] = scoped[0].posting_number
            message = "Отметка сохранена"
            line = None
            if action == "reopen":
                act.confirmed_at, act.confirmed_by = None, None
                message = "Акт открыт для исправления. История отвязки Честного знака сохранена"
            elif action == "void":
                if tx.scalar(
                    select(ReturnRelease.id)
                    .where(ReturnRelease.act_id == act.id, ReturnRelease.status != "applied")
                    .limit(1)
                ):
                    raise Conflict("Сначала завершите обработку отвязки Честного знака этого акта")
                act.voided_at = datetime.now(UTC)
                tx.execute(update(ReturnRecord).where(ReturnRecord.act_id == act.id).values(act_id=None))
                message = "Акт аннулирован. Честный знак автоматически обратно не привязывается"
            elif action == "confirm":
                if not lines or any(not line.decision for line in lines):
                    raise Conflict("Поставьте отметку по каждой строке")
                act.confirmed_at, act.confirmed_by = datetime.now(UTC), actor.id
                message = "Акт подтверждён"
            else:
                if action == "scan":
                    barcode = code.rstrip("\r\n")
                    if not barcode or len(barcode) > 4096:
                        raise DomainError("Проверьте сканируемый код")
                    matches = [
                        line for line in scoped if any(value == barcode for _, value in line.references)
                    ]
                    line = next(
                        (
                            line
                            for line in matches
                            if line.scanned < line.quantity and line.decision != "rejected"
                        ),
                        None,
                    )
                    if line is None:
                        if not matches and (
                            self.orders.is_shipment_sticker(tx, barcode, act.account_id)
                            or tx.scalar(
                                select(ReturnRecord.id)
                                .where(
                                    ReturnRecord.account_id == act.account_id,
                                    or_(
                                        ReturnRecord.barcodes.contains([barcode]),
                                        ReturnRecord.external_id == barcode,
                                        ReturnRecord.posting_number == barcode,
                                    ),
                                )
                                .limit(1)
                            )
                        ):
                            raise Conflict("Отсканирован стикер. Отсканируйте штрихкод товара.")
                        if not matches:
                            raise ReturnBarcodeMismatch("Товар не соответствует возврату.")
                        if all(item.decision == "rejected" for item in matches):
                            raise Conflict("Товар уже отмечен как «Не принят»")
                        raise Conflict("Товар уже полностью принят")
                    line.scanned += 1
                    if return_id is not None and note.strip():
                        line.note = note.strip()
                    if line.scanned == line.quantity:
                        line.decision = "accepted"
                    message = "Товар принят" if line.decision else "Единица товара принята"
                else:
                    line = next((line for line in scoped if line.id == line_id), None)
                    if line is None:
                        raise NotFound("Строка акта не найдена")
                    if decision == "rejected" and not note.strip():
                        raise DomainError("Укажите причину, почему возврат не принят")
                    # A comment on a partially scanned line must preserve the scanned units.
                    if decision != line.decision:
                        line.scanned = line.quantity if decision == "accepted" else 0
                    line.decision, line.note = decision, note.strip()
                    if return_id is not None and decision == "rejected":
                        message = "Товар не принят"
                line.marked_at, line.marked_by = datetime.now(UTC), actor.id
            act.revision += 1
            journal_message = (
                "Сохранена отметка «Не принят»" if action == "mark" and decision == "rejected" else message
            )
            details = {"ok": True, **audit_context, "message": journal_message}
            if line:
                details["posting_number"] = line.posting_number
            tx.add(
                AuditEvent(
                    kind="return_act_" + action,
                    actor_id=actor.id,
                    subject_id=act.id,
                    details=details,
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
                **({"return_id": str(return_id)} if return_id is not None else {}),
            },
            apply,
            audit_context=audit_context,
            scan_code=code if action == "scan" else None,
        )
        return dict(result, act=self.detail(actor, act_id))

    def retry_release(self, actor, act_id):
        actor.require("returns")
        with self.db.transaction(actor) as tx:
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
