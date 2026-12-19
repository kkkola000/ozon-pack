"""Bulk commands preserve account fences and reconcile every ambiguous write by reads."""

import hashlib
import json
import logging
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from pack_v2.infrastructure.jobs import LeaseLost, Queue, enqueue
from pack_v2.infrastructure.models import AuditEvent, Job
from pack_v2.integrations.public import OutcomeUnknown, ReadError, SourceChanged
from pack_v2.modules.identity.public import Identity
from pack_v2.shared.errors import Conflict, DomainError, Forbidden, NotFound

from .models import Operation, OperationCommand
from .preparation import Preparation


class Operations:
    def diagnose(self, actor, market, order, account_id=None):
        from .diagnostics import diagnose

        return diagnose(self, actor, market, order, account_id)

    def __init__(self, db, connections, orders, instances, assembly, documents):
        self.db, self.connections, self.orders = db, connections, orders
        self.instances, self.assembly, self.documents = instances, assembly, documents
        self.assembly.native_guard = self.guard_assembly

    def guard_assembly(self, tx, manifest):
        """Keep physical scans out of an order with an unresolved native packaging write."""
        ids = self.orders.return_order_lock(tx, manifest.account_id, manifest.order_id)
        if tx.scalar(
            select(Operation.id)
            .where(
                Operation.shipment_id.in_(ids),
                Operation.action.in_(("ready", "dispatch", "receive", "reject")),
                Operation.status.in_(("queued", "checking", "uncertain")),
            )
            .limit(1)
        ):
            raise Conflict("Заказ собирается на площадке. Дождитесь результата в разделе «Заказы»")

    def guard_mutation(self, tx, row, manifest):
        self._guard_order(tx, manifest, row.shipment_id)

    def _guard_order(self, tx, manifest, shipment_id):
        self.assembly.guard_return(
            tx,
            manifest.order_id,
            message="Заказ открыт у сборщика. Завершите или отмените сборку перед операцией на площадке",
        )
        self.instances.guard_marking_release(tx, shipment_id)
        if self.assembly.readiness:
            self.assembly.readiness.guard_marking_release(tx, shipment_id)

    def label_progress(self, actor, ids, *, prepare=False):
        actor.require("orders")
        if not 1 <= len(ids) <= 100 or len(set(ids)) != len(ids):
            raise DomainError("Выберите от одного до ста разных отправлений")
        with self.db.transaction(actor) as tx:
            statuses = {UUID(item["shipment_id"]): item["status"] for item in self.documents.view(tx, ids)}
        if prepare:
            for sid in ids:
                if statuses.get(sid) in ("ready", "queued", "processing"):
                    continue
                try:
                    with self.db.transaction(actor) as tx:
                        account_id = self.orders.label_target(tx, sid).account_id
                        actor.require_account(account_id)
                        source = self.connections.source_for_sync(tx, account_id)
                        self.orders.packing_lock(tx, sid)
                        manifest = self.orders.packing_manifest(tx, sid)
                        if not manifest.eligible or manifest.state != "awaiting_dispatch":
                            continue
                        self.guard_assembly(tx, manifest)
                        self._guard_order(tx, manifest, sid)
                        if any(line.required_fields for line in manifest.items):
                            continue
                        self.instances.bulk_guard_plain(tx, manifest)
                        if self.documents.request(tx, source, sid, retry=True, bulk=True):
                            statuses[sid] = self.documents.view(tx, [sid])[0]["status"]
                except DomainError:
                    statuses[sid] = "failed"
        ready = sum(status == "ready" for status in statuses.values())
        pending = sum(status in ("queued", "processing") for status in statuses.values())
        return {"ready": ready, "pending": pending, "total": len(ids)}

    def request(self, actor, command_id, action, shipment_ids, *, confirmation_code=None):
        actor.require("orders")
        if (
            action not in ("ready", "dispatch", "labels", "reset", "receive", "reject")
            or not 1 <= len(shipment_ids) <= 100
            or len(set(shipment_ids)) != len(shipment_ids)
        ):
            raise DomainError("Выберите действие и от одного до ста разных заказов")
        if action in ("receive", "reject"):
            if (
                len(shipment_ids) != 1
                or not confirmation_code
                or not confirmation_code.isascii()
                or not confirmation_code.isdigit()
                or not 1 <= len(confirmation_code) <= 16
            ):
                raise DomainError("Укажите код подтверждения из приложения покупателя")
        elif confirmation_code is not None:
            raise DomainError("Код подтверждения нужен при вручении или отказе")
        if action == "reset" and actor.role not in ("owner", "admin"):
            raise Forbidden("Сброс сборки доступен только администратору")
        fingerprint = hashlib.sha256(
            json.dumps([action, sorted(map(str, shipment_ids))]).encode()
        ).hexdigest()
        try:
            with self.db.transaction(actor) as tx:
                tx.execute(
                    text("SELECT pg_advisory_xact_lock(:key)"),
                    {"key": int.from_bytes(actor.id.bytes[:8], "big", signed=True)},
                )
                old = tx.get(OperationCommand, (actor.id, command_id))
                if old:
                    if old.fingerprint != fingerprint:
                        raise Conflict("ID команды уже использован для другого действия")
                    if confirmation_code:
                        row = tx.get(Operation, UUID(old.operations[0]))
                        if not row.encrypted_confirmation or self.connections.order_box.open(
                            row.encrypted_confirmation
                        ) != confirmation_code.encode("ascii"):
                            raise Conflict("ID команды уже использован для другого кода")
                    return {"operation_ids": old.operations}
                ids = []
                targets = [
                    (self.orders.packing_ready_manifest(tx, sid).account_id, sid) for sid in shipment_ids
                ]
                for account_id, shipment_id in sorted(targets):
                    label = self.connections.account_label(tx, account_id)
                    if action in ("receive", "reject") and label.marketplace != "wildberries":
                        raise DomainError("Действие доступно только для Wildberries eDBS")
                    self.connections.source_at_revision(tx, account_id, label.credential_revision)
                    self.orders.packing_lock(tx, shipment_id)
                    manifest = self.orders.packing_ready_manifest(tx, shipment_id)
                    if tx.scalar(
                        select(Operation.id).where(
                            Operation.shipment_id == shipment_id,
                            Operation.status.in_(("queued", "checking", "uncertain")),
                        )
                    ):
                        raise Conflict(
                            "Заказ уже обрабатывается. Сначала проверьте результат предыдущей операции"
                        )
                    row = Operation(
                        id=uuid4(),
                        actor_id=actor.id,
                        account_id=manifest.account_id,
                        shipment_id=shipment_id,
                        action=action,
                        encrypted_confirmation=self.connections.order_box.seal(
                            confirmation_code.encode("ascii")
                        )
                        if confirmation_code
                        else None,
                        credential_revision=label.credential_revision,
                        source_revision=manifest.assembly_revision,
                        basis=manifest.basis,
                    )
                    row.job_id = enqueue(
                        tx,
                        "orders.operation",
                        "orders.operation:" + str(row.id),
                        {"operation_id": str(row.id)},
                    )
                    tx.get(Job, row.job_id).max_attempts = 30
                    tx.add(row)
                    ids.append(str(row.id))
                tx.add(
                    OperationCommand(
                        actor_id=actor.id, command_id=command_id, fingerprint=fingerprint, operations=ids
                    )
                )
                return {"operation_ids": ids}
        except IntegrityError:
            raise Conflict("Один из заказов уже обрабатывается. Обновите список") from None

    def status(self, actor, ids):
        actor.require("orders")
        with self.db.transaction(actor) as tx:
            rows = list(
                tx.scalars(select(Operation).where(Operation.id.in_(ids), Operation.actor_id == actor.id))
            )
            if len(rows) != len(set(ids)):
                raise NotFound("Операция не найдена")
            numbers = self.orders.packing_numbers(tx, [r.shipment_id for r in rows])
            return [
                {
                    "id": str(r.id),
                    "shipment_id": str(r.shipment_id),
                    "posting_number": numbers.get(r.shipment_id, ""),
                    "action": r.action,
                    "status": r.status,
                    "package_count": len(r.preparation.get("targets") or r.preparation.get("boxes") or [])
                    if r.status == "succeeded"
                    else 0,
                    "message": r.error
                    or ("Готово" if r.status == "succeeded" else "Площадка обрабатывает запрос"),
                }
                for r in rows
            ]

    def recheck(self, actor, ids):
        actor.require("orders")
        with self.db.transaction(actor) as tx:
            rows = list(
                tx.scalars(
                    select(Operation)
                    .where(Operation.id.in_(ids), Operation.actor_id == actor.id)
                    .order_by(Operation.id)
                    .with_for_update()
                )
            )
            if len(rows) != len(set(ids)):
                raise NotFound("Операция не найдена")
            for row in rows:
                old = tx.get(Job, row.job_id)
                if row.status != "uncertain" or old.status in ("pending", "running"):
                    continue
                row.job_id = enqueue(
                    tx,
                    "orders.operation",
                    "orders.operation.recheck:" + str(uuid4()),
                    {"operation_id": str(row.id)},
                )
                tx.get(Job, row.job_id).max_attempts = 30
                row.status = "checking"
        return {"ok": True}

    def _locked(self, tx, job):
        Queue.owned(tx, job)
        row = tx.get(Operation, UUID(job.payload["operation_id"]))
        if row is None or row.job_id != job.id:
            raise LeaseLost("Операция устарела")
        actor = Identity.job_actor(tx, row.actor_id, "orders")
        actor.require_account(row.account_id)
        if row.action == "reset" and actor.role not in ("owner", "admin"):
            raise Forbidden("Недостаточно прав для сброса сборки")
        source = self.connections.source_at_revision(tx, row.account_id, row.credential_revision)
        self.connections.lock_source(tx, source)
        self.orders.packing_lock(tx, row.shipment_id)
        tx.refresh(row, with_for_update=True)
        manifest = self.orders.packing_ready_manifest(tx, row.shipment_id)
        split_sent = row.started_at and row.preparation.get("kind") == "ozon"
        layout_sent = row.preparation.get("kind") == "yandex" and row.preparation.get("write_started")
        wb_sent = source.marketplace == "wildberries" and row.started_at
        if not split_sent and (
            manifest.basis != row.basis
            or manifest.assembly_revision != row.source_revision
            and not (layout_sent or wb_sent)
        ):
            raise SourceChanged("Состав заказа изменился. Повторите сверку")
        return row, actor, source, manifest

    def write(self, job, callback):
        with self.db.transaction() as tx:
            return callback(tx, *self._locked(tx, job))

    def perform(self, job):
        try:
            self.run(job)
        except LeaseLost:
            return
        except OutcomeUnknown:
            self.finish(job, "Площадка обрабатывает запрос. Проверяем результат", retry=True)
        except ReadError as error:
            self.finish(job, str(error), retry=error.retryable)
        except SourceChanged as error:
            self.finish(job, str(error), stale=True)
        except DomainError as error:
            self.finish(job, str(error))
        except Exception as error:
            logging.error("order operation stopped; job=%s; type=%s", job.id, type(error).__name__)
            self.finish(job, "Операция прервана. Проверьте результат", retry=True)

    def run(self, job):
        def begin(tx, row, actor, source, manifest):
            if row.status == "succeeded":
                Queue.finish_in(tx, job)
                return None
            self.guard_mutation(tx, row, manifest)
            if row.action == "reset":
                self.assembly.reset_local(tx, actor, row.shipment_id)
                self._success(tx, job, row)
                return None
            if row.action == "labels":
                if (
                    self.documents.request(tx, source, row.shipment_id, retry=True) is None
                    and source.marketplace == "wildberries"
                ):
                    raise Conflict(
                        "Стикер Wildberries готовится после сканирования товаров в разделе «Сборка»"
                    )
                self._success(tx, job, row)
                return None
            row.status = "checking"
            return row.action, bool(row.started_at), source, manifest, dict(row.preparation)

        saved = self.write(job, begin)
        if saved is None:
            return
        action, started, source, manifest, preparation = saved
        if started and preparation.get("kind") == "ozon":
            Preparation(self).ozon(job, source, manifest, preparation)
            return
        if source.marketplace == "wildberries":
            from .wildberries import run

            return run(self, job, action, started, source, manifest)
        if action == "dispatch" and source.marketplace != "avito":
            raise Conflict("Передача в доставку из этого раздела доступна только для Авито")
        with self.connections.reader_for_sync(source) as reader:
            observed = reader.get_shipment(manifest.posting_number)
        if observed is None or observed.source != source or observed.source_id != manifest.posting_number:
            raise SourceChanged("Площадка не подтвердила заказ")
        expected = {i.source_line_id: i.quantity for i in manifest.items}
        if {i.source_line_id: i.quantity for i in observed.items} != expected:
            raise SourceChanged("Состав заказа на площадке изменился")
        identities = {i.source_line_id: set(i.references) for i in manifest.items}
        if any(
            not identities[i.source_line_id].issubset({(r.kind, r.value) for r in i.product_references})
            for i in observed.items
        ):
            raise SourceChanged("Идентификаторы товаров на площадке изменились")
        reached = (
            observed.state
            in (
                ("in_delivery", "delivered")
                if action == "dispatch"
                else ("awaiting_dispatch", "in_delivery", "delivered")
            )
            and not observed.transition_failed
        )
        if reached:
            if preparation.get("kind") == "yandex":
                # Native readiness alone does not prove that our box distribution was saved.
                with self.connections.instance_client(source) as client:
                    checked = self.instances.bulk_preflight(client, manifest)
                native = checked.posting["yandex"]
                if (
                    native["campaign_id"] != preparation["campaign_id"]
                    or native["data_digest"] != preparation["data_digest"]
                    or not self.instances.bulk_boxes_match(checked, preparation)
                ):
                    raise SourceChanged("Яндекс Маркет не подтвердил сохранённое распределение грузомест")

            def accept(tx, row, actor, source, *_):
                self.orders.packing_observe(tx, source, observed)
                # Bulk preparation confirms marketplace state, not physical scans.
                self._success(tx, job, row)

            self.write(job, accept)
            return
        if started and source.marketplace == "ozon" and observed.transition_failed:

            def retry_failed(tx, row, *_):
                if row.send_count >= 3:
                    return False
                row.started_at = None
                return True

            if self.write(job, retry_failed):
                self.finish(job, "Ozon сообщил ship_failed. Повторяем сборку после проверки", retry=True)
                return
            self.finish(
                job,
                "Ozon не собрал заказ после трёх попыток. Проверьте данные заказа перед новой командой",
                definite=True,
            )
            return
        if observed.state == "cancelled":
            raise SourceChanged("Заказ отменён на площадке")
        if started:
            self.finish(job, "Ожидаем подтверждения операции площадкой", retry=True)
            return
        if observed.state != ("awaiting_dispatch" if action == "dispatch" else "awaiting_assembly") and not (
            source.marketplace == "ozon" and action == "ready" and observed.transition_failed
        ):
            raise Conflict("Статус заказа не допускает выбранное действие")
        with self.connections.instance_client(source) as client:
            fresh = self.instances.bulk_preflight(client, manifest)
        count = sum(p["quantity"] for p in fresh.products)
        if action == "ready" and count > 1:
            if source.marketplace == "avito":
                raise Conflict(
                    "Авито не поддерживает разделение через API панели. Разделите заказ в кабинете площадки"
                )
            if source.marketplace == "ozon":

                def split_plan(tx, row, actor, source, manifest):
                    row.preparation = self.instances.bulk_split_plan(tx, manifest, fresh)
                    return dict(row.preparation)

                preparation = self.write(job, split_plan)
            elif not Preparation(self).yandex(job, source, manifest, fresh, preparation):
                return
        if source.marketplace == "ozon":
            payload = {
                "posting_number": manifest.posting_number,
                "packages": self.instances.split_products(preparation["evidence"], preparation["groups"])
                if preparation.get("kind") == "ozon"
                else [
                    {
                        "products": [
                            {"product_id": int(p["product_id"]), "quantity": p["quantity"]}
                            for p in fresh.products
                        ]
                    }
                ],
            }
        elif source.marketplace == "yandex":
            native = fresh.posting["yandex"]
            payload = {
                "posting_number": manifest.posting_number,
                "campaign_id": native["campaign_id"],
                "layout_digest": native["layout_digest"],
                "data_digest": native["data_digest"],
            }
        else:
            payload = {
                "posting_number": manifest.posting_number,
                "internal_id": fresh.posting["avito"]["internal_id"],
                "products": fresh.posting["products"],
            }
        with self.connections.shipping_client(source) as client:
            if source.marketplace == "avito":
                client.prepare_dispatch(payload) if action == "dispatch" else client.prepare(payload)

            def intent(tx, row, actor, source, manifest):
                if row.started_at:
                    raise Conflict("Повторная отправка операции запрещена")
                self.guard_mutation(tx, row, manifest)
                row.started_at = datetime.now(UTC)
                row.send_count += 1
                tx.add(
                    AuditEvent(
                        kind="order_operation_started",
                        actor_id=row.actor_id,
                        subject_id=row.id,
                        details={"shipment_id": str(row.shipment_id), "action": row.action},
                    )
                )

            self.write(job, intent)
            try:
                if preparation.get("kind") == "ozon":
                    targets = list(client.split(payload))
                    preparation = {**preparation, "targets": targets}
                    self.write(job, lambda tx, row, *_: setattr(row, "preparation", preparation))
                elif action == "dispatch":
                    client.dispatch(payload)
                else:
                    client.ship(payload)
            except ReadError as error:
                if error.status is not None and 400 <= error.status < 500:
                    self.write(job, lambda tx, row, *_: setattr(row, "started_at", None))
                raise
        self.finish(job, "Ожидаем подтверждения операции площадкой", retry=True)

    @staticmethod
    def _success(tx, job, row):
        row.status, row.finished_at, row.error = "succeeded", datetime.now(UTC), None
        Queue.finish_in(tx, job)
        tx.add(
            AuditEvent(
                kind="order_operation_completed",
                actor_id=row.actor_id,
                subject_id=row.id,
                details={"shipment_id": str(row.shipment_id), "action": row.action},
            )
        )

    def finish(self, job, message, *, retry=False, stale=False, definite=False):
        try:
            with self.db.transaction() as tx:
                Queue.owned(tx, job)
                row = tx.get(Operation, UUID(job.payload["operation_id"]), with_for_update=True)
                state = Queue.finish_in(
                    tx, job, retry=retry, failed=True, retry_at=datetime.now(UTC) + timedelta(seconds=10)
                )
                row.error = message
                row.status = (
                    "stale"
                    if stale and not (row.started_at or row.preparation.get("write_started"))
                    else "checking"
                    if state == "pending"
                    else "uncertain"
                    if (row.started_at or row.preparation.get("write_started")) and not definite
                    else "failed"
                )
                if row.status != "checking":
                    tx.add(
                        AuditEvent(
                            kind="order_operation_failed",
                            actor_id=row.actor_id,
                            subject_id=row.id,
                            details={
                                "ok": False,
                                "shipment_id": str(row.shipment_id),
                                "action": row.action,
                                "message": message,
                            },
                        )
                    )
        except LeaseLost:
            return


__all__ = ["Operations"]
