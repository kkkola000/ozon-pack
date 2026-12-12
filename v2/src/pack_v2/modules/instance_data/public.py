"""Requirements and immutable submissions; assembly owns scanner sessions only."""

import json
from collections import Counter
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from sqlalchemy import select

from pack_v2.infrastructure.jobs import enqueue
from pack_v2.infrastructure.models import AuditEvent, Job
from pack_v2.modules.marking.public import UnitBinding
from pack_v2.shared.errors import Conflict, DomainError

from . import policy, yandex_policy
from .models import InstanceContext, Submission, UnitDetail

IN_FLIGHT = ("prepared", "checking", "uncertain")


@dataclass(frozen=True)
class Detail:
    unit_id: object
    item_id: object
    product_id: str
    exemplar_id: str
    revision: int
    allocation_id: object
    values: dict = dataclass_field(repr=False)
    input_errors: tuple[str, ...] = ()


class InstanceData:
    def diagnostics(self, tx, shipment_id):
        row = tx.scalar(
            select(InstanceContext)
            .where(InstanceContext.shipment_id == shipment_id)
            .order_by(InstanceContext.created_at.desc())
            .limit(1)
        )
        if row is None:
            return {"context_present": False}
        batch = tx.scalar(
            select(Submission)
            .where(Submission.context_id == row.id)
            .order_by(Submission.created_at.desc(), Submission.id.desc())
            .limit(1)
        )
        job = tx.get(Job, batch.job_id if batch else row.job_id)
        return {
            "context_present": True,
            "context_status": row.status,
            "status": batch.status if batch else None,
            "attempts": job.attempts,
            "write_started": bool(batch and batch.set_started_at),
            "write_acknowledged": bool(batch and batch.set_acknowledged_at),
            "requirements": row.requirements,
            "checks": batch.field_results if batch else {},
            "message": batch.error if batch else row.error,
        }

    def __init__(self, db, connections, orders, marking, box):
        self.db, self.connections, self.orders, self.marking, self.box = db, connections, orders, marking, box
        self.documents = None
        self.on_data_ready = None
        self.edit_guard = None
        self.require_live_assembly = None
        orders.on_observed = self.observe_cancellation

    def observe_cancellation(self, tx, shipment_id, snapshot):
        if (
            snapshot.source.marketplace != "ozon"
            or snapshot.state != "cancelled"
            or not snapshot.cancelled_before_delivery
        ):
            return
        manifest = self.orders.packing_manifest(tx, shipment_id)
        if (
            manifest.account_id != snapshot.source.account_id
            or manifest.state != "cancelled"
            or manifest.posting_number != snapshot.source_id
        ):
            return
        # Terminal provider evidence fences all queued writes through their normal manifest guards.
        self.marking.release_cancelled(tx, manifest.account_id, shipment_id, snapshot.observed_at)

    def bulk_preflight(self, client, manifest):
        """Bulk readiness never substitutes for the supplemental-data assembly workflow."""
        fresh = client.discover(manifest.posting_number)
        if fresh.source.account_id != manifest.account_id or fresh.posting_number != manifest.posting_number:
            raise Conflict("Ответ площадки относится к другому отправлению или кабинету")
        req = policy.requirements(manifest, fresh)
        if any(
            r["cis"] or r["gtd"] or r["extra"] or r["unknown"] or r["unsupported_missing"]
            for r in req.values()
        ):
            raise Conflict(
                "Заказ требует дополнительных данных. Откройте сборку и укажите Честный знак, ГТД или другие данные"
            )
        return fresh

    @staticmethod
    def bulk_boxes_match(fresh, plan):
        return yandex_policy.layout_matches(fresh, plan)

    @staticmethod
    def bulk_plain(fresh):
        """A native-only split cannot guess ownership of existing instance data."""
        if any(
            e.get("marks")
            or e.get("gtd")
            or e.get("rnpt")
            or e.get("weight")
            or e.get("native_short_cis")
            or e.get("uin")
            or e.get("countryCode")
            for p in fresh.products
            for e in p["exemplars"]
        ):
            raise Conflict("В заказе уже есть данные экземпляров. Разделите его через окно сборки")

    def bulk_split_plan(self, tx, manifest, fresh):
        """Freeze real order units without recording physical scans or inventing exemplars."""
        if fresh.posting["status"] != "awaiting_packaging":
            raise Conflict("Ozon уже изменил статус. Разделение доступно до сборки на площадке")
        if not 2 <= sum(p["quantity"] for p in fresh.products) <= 100:
            raise Conflict("Можно автоматически разделить от двух до ста единиц товара")
        self.bulk_plain(fresh)
        self.bulk_guard_plain(tx, manifest)
        units = self.orders.packing_plan(tx, manifest)
        if not 2 <= len(units) <= 100:
            raise Conflict("Можно автоматически разделить от двух до ста единиц товара")
        items = {i.item_id: policy.product_key(i) for i in manifest.items}
        return {
            "kind": "ozon",
            "groups": [[str(u.unit_id)] for u in units],
            "evidence": {
                "baseline": {"requirements_only": True},
                "requirements": policy.requirements(manifest, fresh),
                "untracked_units": {
                    str(u.unit_id): {"product_id": items[u.item_id], "value": {}} for u in units
                },
            },
            "targets": [],
        }

    def bulk_guard_plain(self, tx, manifest):
        details = list(tx.scalars(select(UnitDetail).where(UnitDetail.shipment_id == manifest.shipment_id)))
        if self.marking.values(tx, manifest.shipment_id, [d.unit_id for d in details]) or any(
            any(self._open(d.encrypted_values).values()) for d in details
        ):
            raise Conflict("В панели уже есть данные экземпляров. Продолжите в окне сборки")

    def _seal(self, value):
        return self.box.seal(json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode())

    def _open(self, value):
        return json.loads(self.box.open(value))

    @staticmethod
    def _context(tx, context_id):
        row = tx.get(InstanceContext, context_id) if context_id else None
        if row is None:
            raise Conflict("Требования к экземплярам ещё не получены")
        return row

    @staticmethod
    def _effective_status(tx, row):
        job = tx.get(Job, row.job_id)
        if row.status in ("queued", "reading") and (
            job.status in ("failed", "succeeded")
            or job.status == "running"
            and job.lease_until <= datetime.now(UTC)
            and job.attempts >= job.max_attempts
        ):
            return "failed"
        return row.status

    def ensure_context(self, tx, session, manifest):
        if session.instance_context_id:
            row = self._context(tx, session.instance_context_id)
            return self._effective_status(tx, row), row.error
        outstanding = tx.scalar(
            select(Submission).where(
                Submission.shipment_id == manifest.shipment_id, Submission.status.in_(IN_FLIGHT)
            )
        )
        if outstanding:
            previous = self._context(tx, outstanding.context_id)
            if (
                previous.status == "ready"
                and previous.credential_revision == session.credential_revision
                and previous.source_revision == manifest.assembly_revision
                and previous.basis == manifest.basis
            ):
                session.instance_context_id = previous.id
                return "ready", None
            raise Conflict("Предыдущая передача данных не завершена. Сначала проверьте её результат")
        existing = tx.scalar(
            select(InstanceContext)
            .where(
                InstanceContext.shipment_id == manifest.shipment_id,
                InstanceContext.status.in_(("queued", "reading")),
            )
            .with_for_update()
        )
        if existing and (
            existing.credential_revision != session.credential_revision
            or existing.source_revision != manifest.assembly_revision
            or existing.basis != manifest.basis
        ):
            existing.status = "stale"
            tx.flush()
            existing = None
        if existing is None:
            context_id = uuid4()
            job_id = enqueue(
                tx,
                "instances.discover",
                "instances.discover:" + str(context_id),
                {"context_id": str(context_id)},
            )
            existing = InstanceContext(
                policy_version=policy.POLICY_VERSION,
                id=context_id,
                account_id=manifest.account_id,
                order_id=manifest.order_id,
                shipment_id=manifest.shipment_id,
                credential_revision=session.credential_revision,
                source_revision=manifest.assembly_revision,
                basis=manifest.basis,
                posting_number=manifest.posting_number,
                job_id=job_id,
            )
            tx.add(existing)
            tx.flush()
        session.instance_context_id = existing.id
        return self._effective_status(tx, existing), existing.error

    def opening_job(self, tx, session, manifest):
        """Prepare discovery without advancing scans or bypassing an in-flight write."""
        status, _ = self.ensure_context(tx, session, manifest)
        if status not in ("queued", "reading"):
            return None
        return self._context(tx, session.instance_context_id).job_id

    def _details(self, tx, row):
        return [
            Detail(
                d.unit_id,
                d.item_id,
                d.product_id,
                d.exemplar_id,
                d.revision,
                d.allocation_id,
                self._open(d.encrypted_values),
                tuple(d.input_errors),
            )
            for d in tx.scalars(
                select(UnitDetail)
                .where(UnitDetail.shipment_id == row.shipment_id)
                .order_by(UnitDetail.product_id, UnitDetail.exemplar_id)
            )
        ]

    @staticmethod
    def _guard_context(row, manifest):
        if (
            row.status != "ready"
            or row.source_revision != manifest.assembly_revision
            or row.basis != manifest.basis
            or not manifest.eligible
        ):
            raise Conflict("Требования или состав отправления изменились. Нужна повторная сверка")

    def bind(self, tx, actor, context_id, manifest, planned):
        row = self._context(tx, context_id)
        self._guard_context(row, manifest)
        if any(r["unknown"] for r in row.requirements.values()):
            raise Conflict("Площадка вернула неполные требования к Честному знаку или ГТД. Повторите сверку")
        if any(r["unsupported_missing"] for r in row.requirements.values()):
            raise Conflict(
                "Площадка требует дополнительные сведения (РНПТ, вес, IMEI или страну). Укажите их в кабинете и повторите сверку"
            )
        snapshot = self._open(row.encrypted_snapshot)
        if snapshot.get("requirements_only"):
            if (
                self._has_fields(row)
                or tx.scalar(
                    select(UnitDetail.unit_id).where(UnitDetail.shipment_id == row.shipment_id).limit(1)
                )
                is not None
            ):
                raise Conflict("Нужна полная сверка экземпляров отправления")
            if Counter(u.item_id for u in planned) != Counter(
                {item.item_id: item.quantity for item in manifest.items}
            ):
                raise Conflict("Распределение товаров не совпадает с отправлением")
            return
        if snapshot.get("marketplace") == "yandex" and not snapshot["native"].get("has_layout", True):
            snapshot["layout_requested"] = True
            row.encrypted_snapshot = self._seal(snapshot)
        by_item = {i.item_id: i for i in manifest.items}
        existing = {
            d.unit_id: d
            for d in tx.scalars(select(UnitDetail).where(UnitDetail.shipment_id == row.shipment_id))
        }
        current_marks = self.marking.values(tx, row.shipment_id, existing)
        if snapshot.get("marketplace") == "yandex":
            yandex_policy.align_snapshot(snapshot, planned, by_item, existing, current_marks)
            row.encrypted_snapshot = self._seal(snapshot)
        source = {str(p["product_id"]): p["exemplars"] for p in snapshot["products"]}
        for item_id, item in by_item.items():
            units = sorted((u for u in planned if u.item_id == item_id), key=lambda u: u.ordinal)
            key = policy.product_key(item)
            slots = source[key]
            if len(units) != len(slots):
                raise Conflict("Распределение экземпляров не совпадает с отправлением")
            known = {existing[u.unit_id].exemplar_id for u in units if u.unit_id in existing}
            free = iter(slot for slot in slots if slot["exemplar_id"] not in known)
            for unit in units:
                detail = existing.get(unit.unit_id)
                slot = (
                    next((s for s in slots if s["exemplar_id"] == detail.exemplar_id), None)
                    if detail
                    else next(free, None)
                )
                if slot is None:
                    raise Conflict(
                        "Идентификаторы экземпляров изменились. Требуется сверка привязки Честного знака"
                    )
                if detail and (
                    detail.exemplar_id != slot["exemplar_id"]
                    or detail.product_id != key
                    or detail.allocation_id != unit.allocation_id
                ):
                    raise Conflict(
                        "Идентификаторы экземпляров изменились. Требуется сверка привязки Честного знака"
                    )
                remote_gtd = slot.get("gtd") if not slot.get("is_gtd_absent") else None
                if detail is None:
                    values = {"base_gtd": remote_gtd}
                    if remote_gtd:
                        values["gtd"] = remote_gtd
                    detail = UnitDetail(
                        unit_id=unit.unit_id,
                        account_id=manifest.account_id,
                        order_id=manifest.order_id,
                        shipment_id=manifest.shipment_id,
                        allocation_id=unit.allocation_id,
                        item_id=item_id,
                        product_id=key,
                        exemplar_id=slot["exemplar_id"],
                        encrypted_values=self._seal(values),
                    )
                    tx.add(detail)
                else:
                    values = self._open(detail.encrypted_values)
                    if remote_gtd != values.get("base_gtd"):
                        if values.get("gtd") not in (values.get("base_gtd"), remote_gtd):
                            raise Conflict("ГТД изменена и в панели, и на площадке. Сверьте данные")
                        values.update({"base_gtd": remote_gtd})
                        values.pop("gtd", None)
                        if remote_gtd:
                            values["gtd"] = remote_gtd
                        detail.encrypted_values, detail.revision = self._seal(values), detail.revision + 1
                for field in ("rnpt", "weight", "imei", "origin_country"):
                    native = (
                        next((m["mark"] for m in slot.get("marks", []) if m["mark_type"] == "imei"), None)
                        if field == "imei"
                        else slot.get(field)
                    )
                    before = values.get("base_" + field)
                    if native != before:
                        if values.get(field) not in (None, before, native):
                            raise Conflict(
                                "Дополнительные данные изменены и в панели, и на площадке. Сверьте экземпляры"
                            )
                        values.pop(field, None)
                        if native:
                            values[field] = native
                        detail.revision = (detail.revision or 0) + 1
                    values["base_" + field] = native
                detail.encrypted_values = self._seal(values)
                remote_mark = next(
                    (m["mark"] for m in slot.get("marks", []) if m["mark_type"] == "mandatory_mark"), None
                )
                local_mark = current_marks.get(unit.unit_id)
                # Yandex can return only the short CIS. Its identity still proves that
                # a previously accepted assignment has not been removed remotely.
                if (
                    local_mark
                    and snapshot.get("marketplace") == "yandex"
                    and yandex_policy.matches(slot.get("native_short_cis"), local_mark.raw)
                ):
                    remote_mark = local_mark.raw
                if local_mark and (
                    not remote_mark or not self.marking.equivalent(remote_mark, local_mark.raw)
                ):
                    # A fresh complete read after cancellation may confirm external deletion.
                    # Never resurrect an accepted code automatically or release its reservation
                    # before a replacement has been confirmed by the marketplace.
                    elsewhere = any(
                        self.marking.equivalent(m["mark"], local_mark.raw)
                        for p in snapshot["products"]
                        for e in p["exemplars"]
                        for m in e.get("marks", [])
                        if m["mark_type"] == "mandatory_mark"
                    )
                    if not elsewhere and self.marking.accepted(tx, local_mark.assignment_id):
                        self.marking.retire(tx, local_mark.assignment_id, actor.id, "native_removed")
                        detail.revision += 1
                        detail.input_errors = [v for v in detail.input_errors if v != "cis"]
                        local_mark = None
                if remote_mark and local_mark and not self.marking.equivalent(remote_mark, local_mark.raw):
                    raise Conflict(
                        "Честный знак на площадке отличается от привязанного к единице товара. Нужна сверка"
                    )
                if remote_mark and not local_mark:
                    self.marking.assert_native_import(tx, manifest.shipment_id, unit.unit_id, remote_mark)
                    self.marking.capture(
                        tx,
                        None,
                        UnitBinding(
                            manifest.account_id,
                            manifest.order_id,
                            manifest.shipment_id,
                            unit.unit_id,
                            unit.allocation_id,
                            manifest.posting_number,
                        ),
                        remote_mark,
                        expected_gtins=self.marking.gtins(item.gtins),
                    )
        tx.flush()
        self.prepare(tx, row)

    def _fingerprint(self, tx, row):
        details = self._details(tx, row)
        marks = self.marking.values(tx, row.shipment_id, [d.unit_id for d in details])
        value = [
            row.signature,
            [
                (
                    str(d.unit_id),
                    d.product_id,
                    d.exemplar_id,
                    d.revision,
                    str(marks[d.unit_id].assignment_id) if d.unit_id in marks else None,
                    marks[d.unit_id].fingerprint if d.unit_id in marks else None,
                )
                for d in details
            ],
        ]
        return policy.digest(value), details, marks

    def _has_fields(self, row):
        return any(r["cis"] or r["gtd"] or r.get("extra") for r in row.requirements.values()) or bool(
            self._open(row.encrypted_snapshot).get("layout_requested")
        )

    def _complete(self, row, details, marks):
        if self._open(row.encrypted_snapshot).get("requirements_only"):
            return not self._has_fields(row) and not details and not marks
        return len(details) == sum(r["quantity"] for r in row.requirements.values()) and all(
            (not row.requirements[d.product_id]["cis"] or d.unit_id in marks)
            and (not row.requirements[d.product_id]["gtd"] or "gtd" in d.values)
            and all(d.values.get(f) for f in row.requirements[d.product_id].get("extra", ()))
            for d in details
        )

    def _editable(self, tx, row):
        if self.edit_guard and self._open(row.encrypted_snapshot).get("marketplace") == "yandex":
            self.edit_guard(tx, row.shipment_id)
        ongoing = tx.scalar(
            select(Submission).where(
                Submission.shipment_id == row.shipment_id, Submission.status.in_(IN_FLIGHT)
            )
        )
        if ongoing:
            raise Conflict("Данные уже передаются или результат не подтверждён. Дождитесь проверки площадки")

    def _request(self, row, details, marks):
        snapshot = self._open(row.encrypted_snapshot)
        builder = yandex_policy.to_request if snapshot.get("marketplace") == "yandex" else policy.to_request
        return builder(snapshot, details, marks)

    def prepare(self, tx, row):
        fingerprint, details, marks = self._fingerprint(tx, row)
        if not self._has_fields(row) or not self._complete(row, details, marks):
            return None
        old = tx.scalar(
            select(Submission).where(Submission.context_id == row.id, Submission.fingerprint == fingerprint)
        )
        if old:
            return old.id
        self._editable(tx, row)
        request = self._request(row, details, marks)
        unit_ids = {d.product_id + ":" + d.exemplar_id: str(d.unit_id) for d in details}
        packet = {
            "request": request,
            "unit_ids": unit_ids,
            "assignments": {str(uid): str(value.assignment_id) for uid, value in marks.items()},
        }
        rejected = tx.scalar(
            select(Submission)
            .where(Submission.context_id == row.id, Submission.status.in_(("rejected", "retryable")))
            .order_by(Submission.created_at.desc(), Submission.id.desc())
            .limit(1)
        )
        if rejected:
            packet["previous_rejected"] = self._open(rejected.encrypted_payload)["request"]
        batch_id = uuid4()
        job_id = enqueue(
            tx, "instances.submit", "instances.submit:" + str(batch_id), {"batch_id": str(batch_id)}
        )
        tx.get(Job, job_id).max_attempts = 30
        batch = Submission(
            id=batch_id,
            context_id=row.id,
            account_id=row.account_id,
            shipment_id=row.shipment_id,
            fingerprint=fingerprint,
            encrypted_payload=self._seal(packet),
            job_id=job_id,
        )
        tx.add(batch)
        tx.flush()
        self.marking.transmissions(tx, batch.id, [m.assignment_id for m in marks.values()], "pending")
        return batch_id

    def capture(self, tx, actor, context_id, manifest, unit_id, code):
        row = self._context(tx, context_id)
        self._guard_context(row, manifest)
        self._editable(tx, row)
        detail = tx.get(UnitDetail, unit_id)
        if (
            detail is None
            or detail.shipment_id != row.shipment_id
            or not row.requirements[detail.product_id]["cis"]
        ):
            raise Conflict("Для этой единицы не ожидается Честный знак")
        item = next(i for i in manifest.items if i.item_id == detail.item_id)
        fingerprint, _, _ = self._fingerprint(tx, row)
        previous = tx.scalar(
            select(Submission).where(Submission.context_id == row.id, Submission.fingerprint == fingerprint)
        )
        may_replace = bool(
            previous
            and (
                previous.status == "rejected"
                and "cis" in previous.field_errors.get(str(unit_id), [])
                or previous.status == "retryable"
            )
        )
        assignment_id, changed = self.marking.capture(
            tx,
            actor.id,
            UnitBinding(
                row.account_id,
                row.order_id,
                row.shipment_id,
                unit_id,
                detail.allocation_id,
                row.posting_number,
            ),
            code,
            expected_gtins=self.marking.gtins(item.gtins),
            may_replace=may_replace,
        )
        detail.input_errors = [v for v in detail.input_errors if v != "cis"]
        if changed or may_replace:
            detail.revision += 1
            tx.flush()
            self.prepare(tx, row)
        return {"assignment_id": str(assignment_id), "changed": changed}

    def save_gtd(self, tx, actor, context_id, manifest, unit_id, value, *, absent=False):
        row = self._context(tx, context_id)
        self._guard_context(row, manifest)
        self._editable(tx, row)
        market = self._open(row.encrypted_snapshot).get("marketplace")
        if absent and market == "yandex":
            raise DomainError("Яндекс Маркет требует номер ГТД. Укажите его в поле под товаром")
        if absent and market == "wildberries":
            raise DomainError("Укажите номер декларации в поле под товаром")
        value = value.strip()
        if type(absent) is not bool or absent and value:
            raise DomainError("Выберите «Не указывать» либо укажите номер ГТД")
        if self.marking.looks_like(value):
            raise DomainError("Сканируйте Честный знак в поле сканирования, а не в поле ГТД")
        if not absent and (not 1 <= len(value) <= 100 or not value.isprintable()):
            raise DomainError("Укажите номер ГТД без управляющих символов, до 100 знаков")
        if market == "wildberries" and not 17 <= len(value) <= 29:
            raise DomainError("Wildberries принимает номер ДТ длиной от 17 до 29 символов")
        detail = tx.get(UnitDetail, unit_id)
        if (
            detail is None
            or detail.shipment_id != row.shipment_id
            or not row.requirements[detail.product_id]["gtd"]
        ):
            raise Conflict("Для этой единицы не требуется ГТД")
        data = self._open(detail.encrypted_values)
        detail.input_errors = [v for v in detail.input_errors if v != "gtd"]
        fingerprint, _, _ = self._fingerprint(tx, row)
        previous = tx.scalar(
            select(Submission).where(Submission.context_id == row.id, Submission.fingerprint == fingerprint)
        )
        retry = bool(
            previous
            and previous.status == "rejected"
            and any(field in previous.field_errors.get(str(unit_id), []) for field in ("gtd", "data"))
        )
        value = None if absent else value
        if "gtd" not in data or data["gtd"] != value or retry:
            data["gtd"] = value
            detail.encrypted_values, detail.revision = self._seal(data), detail.revision + 1
            tx.add(
                AuditEvent(
                    actor_id=actor.id,
                    kind="instance_gtd_saved",
                    subject_id=unit_id,
                    details={"shipment_id": str(row.shipment_id), "revision": detail.revision},
                )
            )
            tx.flush()
            self.prepare(tx, row)

    def save_extra(self, tx, actor, context_id, manifest, unit_id, field, value):
        row = self._context(tx, context_id)
        self._guard_context(row, manifest)
        self._editable(tx, row)
        detail = tx.get(UnitDetail, unit_id)
        if (
            detail is None
            or detail.shipment_id != row.shipment_id
            or field not in row.requirements[detail.product_id].get("extra", ())
        ):
            raise Conflict("Для этой единицы не требуется указанное поле")
        value = value.strip()
        if field == "weight":
            if self._open(row.encrypted_snapshot).get("marketplace") == "yandex":
                if not value.isascii() or not value.isdigit() or not 1 <= int(value) <= 100000000:
                    raise DomainError("Укажите вес целым числом в граммах")
                value = int(value)
            else:
                try:
                    if len(value) > 32 or any(c not in "0123456789.," for c in value):
                        raise InvalidOperation
                    number = Decimal(value.replace(",", "."))
                    if not number.is_finite() or not 0 < number <= 100000000:
                        raise InvalidOperation
                except InvalidOperation:
                    raise DomainError("Укажите положительный вес числом") from None
                value = int(number) if number == int(number) else float(number)
            req = row.requirements[detail.product_id]
            if (
                req.get("weight_min")
                and Decimal(str(value)) < Decimal(str(req["weight_min"]))
                or req.get("weight_max")
                and Decimal(str(value)) > Decimal(str(req["weight_max"]))
            ):
                raise DomainError("Вес не соответствует диапазону, указанному площадкой")
        elif field == "origin_country":
            if not value.isascii() or not value.isdigit() or len(value) != 3 or value == "000":
                raise DomainError("Укажите трёхзначный код страны происхождения")
        elif field == "imei":
            if len(value) != 15 or not value.isascii() or not value.isdigit():
                raise DomainError("IMEI должен содержать 15 цифр")
        elif (
            field != "rnpt"
            or not 1 <= len(value) <= 100
            or not value.isprintable()
            or self.marking.looks_like(value)
        ):
            raise DomainError("Укажите РНПТ без управляющих символов, до 100 знаков")
        values = self._open(detail.encrypted_values)
        if values.get(field) == value:
            fingerprint, _, _ = self._fingerprint(tx, row)
            previous = tx.scalar(
                select(Submission).where(
                    Submission.context_id == row.id, Submission.fingerprint == fingerprint
                )
            )
            if not previous or previous.status != "rejected":
                return previous.id if previous else self.prepare(tx, row)
        values[field] = value
        detail.encrypted_values, detail.revision = self._seal(values), detail.revision + 1
        detail.input_errors = [v for v in detail.input_errors if v != field]
        tx.add(
            AuditEvent(
                kind="instance_extra_saved",
                actor_id=actor.id,
                subject_id=unit_id,
                details={"shipment_id": str(row.shipment_id), "field": field, "revision": detail.revision},
            )
        )
        tx.flush()
        return self.prepare(tx, row)

    def view(self, tx, context_id, manifest, scanned=(), last_unit_id=None):
        if context_id is None:
            return {
                "status": "pending",
                "message": "Получаем требования к Честному знаку и ГТД",
                "can_verify": False,
                "items": {},
                "pending_unit_id": None,
            }
        row = self._context(tx, context_id)
        if self._effective_status(tx, row) != "ready":
            return {
                "status": "pending"
                if self._effective_status(tx, row) in ("queued", "reading")
                else "blocked",
                "message": row.error or "Получаем требования к Честному знаку и ГТД",
                "can_verify": False,
                "items": {},
                "pending_unit_id": None,
            }
        fingerprint, details, marks = self._fingerprint(tx, row)
        batch = tx.scalar(
            select(Submission).where(Submission.context_id == row.id, Submission.fingerprint == fingerprint)
        )
        status = batch.status if batch else "needs_data" if self._has_fields(row) else "accepted"
        if status in ("prepared", "checking"):
            job = tx.get(Job, batch.job_id)
            if job.status in ("failed", "succeeded"):
                status = "uncertain"
        current = (
            row.source_revision == manifest.assembly_revision
            and row.basis == manifest.basis
            and manifest.eligible
        )
        if not current:
            status = "stale"
        proof_batches = list(tx.scalars(select(Submission.id).where(Submission.context_id == row.id)))
        accepted_marks = self.marking.proven(tx, proof_batches, [m.assignment_id for m in marks.values()])
        items = {}
        for item in manifest.items:
            req = row.requirements.get(policy.product_key(item), {})
            units = []
            for d in (d for d in details if d.item_id == item.item_id):
                failures = (batch.field_errors.get(str(d.unit_id), []) if batch else []) + list(
                    d.input_errors
                )
                proof = batch.field_results.get(str(d.unit_id), {}) if batch else {}
                units.append(
                    {
                        "id": str(d.unit_id),
                        "scanned": d.unit_id in scanned,
                        "gtd_required": bool(req.get("gtd")),
                        "extra": [
                            {
                                "field": field,
                                "value": d.values.get(field, ""),
                                "status": "rejected"
                                if field in failures or "data" in failures
                                else "accepted"
                                if current and (status == "accepted" or proof.get(field) == "accepted")
                                else "saved"
                                if d.values.get(field)
                                else "empty",
                            }
                            for field in req.get("extra", ())
                        ],
                        "gtd_omission_allowed": self._open(row.encrypted_snapshot).get("marketplace")
                        not in ("yandex", "wildberries"),
                        "market_cis_status": proof.get("cis_status"),
                        "market_cis_substatus": proof.get("cis_substatus"),
                        "market_cis_message": proof.get("cis_message"),
                        "gtd": d.values.get("gtd") or "",
                        "gtd_omitted": "gtd" in d.values and d.values["gtd"] is None,
                        "gtd_status": "rejected"
                        if "gtd" in failures or "data" in failures
                        else "accepted"
                        if current and (status == "accepted" or proof.get("gtd") == "accepted")
                        else "saved"
                        if "gtd" in d.values
                        else "empty",
                        "cis_status": "rejected"
                        if "cis" in failures
                        else "accepted"
                        if current
                        and (
                            status == "accepted"
                            or proof.get("cis") == "accepted"
                            or d.unit_id in marks
                            and marks[d.unit_id].assignment_id in accepted_marks
                        )
                        and d.unit_id in marks
                        else "saved"
                        if d.unit_id in marks
                        else "empty",
                    }
                )
            marked = bool(req.get("cis"))
            color = (
                "rejected"
                if any(u["cis_status"] == "rejected" for u in units)
                else "accepted"
                if units and all(u["cis_status"] == "accepted" for u in units)
                else "pending"
            )
            items[str(item.item_id)] = {"cis": marked, "mark_status": color, "units": units}
        missing = [
            d.unit_id
            for d in details
            if d.unit_id in scanned and row.requirements[d.product_id]["cis"] and d.unit_id not in marks
        ]
        rejected = [
            d.unit_id
            for d in details
            if d.unit_id in scanned and batch and "cis" in batch.field_errors.get(str(d.unit_id), [])
        ]
        retryable = [
            d.unit_id
            for d in details
            if batch
            and batch.status == "retryable"
            and row.requirements[d.product_id]["cis"]
            and batch.field_results.get(str(d.unit_id), {}).get("cis") != "accepted"
        ]
        waiting = missing or rejected or retryable
        pending = last_unit_id if last_unit_id in waiting else waiting[0] if len(waiting) == 1 else None
        current = (
            row.source_revision == manifest.assembly_revision
            and row.basis == manifest.basis
            and manifest.eligible
        )
        return {
            "status": status,
            "message": batch.error
            if batch and batch.error
            else "Проверяем данные экземпляров на площадке"
            if status in ("prepared", "checking")
            else "",
            "can_verify": status == "accepted" and current and self._complete(row, details, marks),
            "can_complete_sticker": status == "not_recorded"
            and current
            and self._complete(row, details, marks),
            "items": items,
            "pending_unit_id": str(pending) if pending else None,
            "batch_id": str(batch.id) if batch else None,
        }

    def guard_marking_release(self, tx, shipment_id):
        manifest = self.orders.packing_manifest(tx, shipment_id)
        ongoing = tx.scalar(
            select(Submission.id)
            .join(InstanceContext, InstanceContext.id == Submission.context_id)
            .where(InstanceContext.order_id == manifest.order_id, Submission.status.in_(IN_FLIGHT))
            .limit(1)
        )
        if ongoing:
            raise Conflict(
                "Данные заказа передаются или результат не подтверждён. Дождитесь сверки площадки перед отвязкой"
            )

    @staticmethod
    def marking_released(tx, unit_id):
        row = tx.get(UnitDetail, unit_id)
        if row:
            row.revision += 1
            row.input_errors = [e for e in row.input_errors if e != "cis"]

    def yandex_layout(self, tx, context_id, manifest, units):
        row = self._context(tx, context_id)
        if row.status != "ready" or not row.encrypted_snapshot:
            return [[str(u.unit_id) for u in units]] if units else []
        snapshot = self._open(row.encrypted_snapshot)
        if snapshot.get("layout_groups") is not None:
            return snapshot["layout_groups"]
        details = self._details(tx, row)
        index = {(d.product_id, d.exemplar_id): str(d.unit_id) for d in details}
        groups = []
        for box in snapshot["native"]["boxes"]:
            group = [
                index[(str(e["id"]), str(slot))]
                for e in box["items"]
                for slot in e["slots"]
                if (str(e["id"]), str(slot)) in index
            ]
            if group:
                groups.append(group)
        return groups

    def save_yandex_layout(self, tx, actor, context_id, manifest, groups):
        row = self._context(tx, context_id)
        self._guard_context(row, manifest)
        self._editable(tx, row)
        snapshot = self._open(row.encrypted_snapshot)
        if (
            snapshot.get("marketplace") != "yandex"
            or manifest.state != "awaiting_assembly"
            or snapshot["native"]["status"] != "PROCESSING"
            or snapshot["native"]["substatus"] != "STARTED"
        ):
            raise Conflict("Грузоместа Яндекс Маркета меняются до статуса «Готов к отгрузке»")
        details = self._details(tx, row)
        groups = yandex_policy.validate_groups(groups, details)
        if groups == self.yandex_layout(tx, row.id, manifest, self.orders.packing_plan(tx, manifest)):
            return None
        snapshot["layout_groups"], snapshot["layout_requested"] = groups, True
        snapshot["layout_revision"] = snapshot.get("layout_revision", 0) + 1
        row.encrypted_snapshot = self._seal(snapshot)
        row.signature = policy.digest(
            [policy.signature(snapshot["products"], row.requirements), groups, snapshot["layout_revision"]]
        )
        if self.documents:
            self.documents.invalidate(tx, row.shipment_id)
        tx.add(
            AuditEvent(
                actor_id=actor.id,
                kind="yandex_layout_saved",
                subject_id=row.shipment_id,
                details={"packages": len(groups)},
            )
        )
        tx.flush()
        return self.prepare(tx, row)

    def observe_yandex(self, tx, row, manifest, fresh):
        snapshot = self._open(row.encrypted_snapshot)
        snapshot.update(
            products=fresh.products, native=fresh.posting["yandex"], multi_box_qty=fresh.multi_box_qty
        )
        details = self._details(tx, row)
        marks = self.marking.values(tx, row.shipment_id, [d.unit_id for d in details])
        planned = self.orders.packing_plan(tx, manifest)
        yandex_policy.align_snapshot(
            snapshot, planned, {i.item_id: i for i in manifest.items}, {d.unit_id: d for d in details}, marks
        )
        if "layout_groups" in snapshot:
            index = {(d.product_id, d.exemplar_id): str(d.unit_id) for d in details}
            snapshot["layout_groups"] = [
                [index[(str(e["id"]), str(slot))] for e in box["items"] for slot in e["slots"]]
                for box in snapshot["native"]["boxes"]
            ]
        row.encrypted_snapshot = self._seal(snapshot)

    def observe_yandex_dispatch(self, tx, context_id, manifest, fresh):
        row = self._context(tx, context_id)
        self._guard_context(row, manifest)
        self.observe_yandex(tx, row, manifest, fresh)

    def label_units(self, tx, shipment_id, layout_digest):
        row = tx.scalar(
            select(InstanceContext)
            .where(InstanceContext.shipment_id == shipment_id, InstanceContext.status == "ready")
            .order_by(InstanceContext.created_at.desc(), InstanceContext.id.desc())
            .limit(1)
        )
        if row is None:
            raise Conflict("Откройте сборку для сверки грузомест")
        snapshot = self._open(row.encrypted_snapshot)
        manifest = self.orders.packing_manifest(tx, shipment_id)
        if (
            snapshot.get("marketplace") != "yandex"
            or snapshot["native"].get("layout_digest") != layout_digest
            or not (
                self.view(tx, row.id, manifest)["can_verify"]
                or self.view(tx, row.id, manifest).get("can_complete_sticker")
            )
        ):
            raise Conflict("Данные грузомест изменились. Повторите сверку перед получением ярлыков")
        return self.yandex_layout(tx, row.id, manifest, self.orders.packing_plan(tx, manifest))

    def check_yandex_dispatch(self, client, manifest, evidence):
        fresh = client.discover(manifest.posting_number)
        if (
            fresh.source.account_id != manifest.account_id
            or fresh.posting["yandex"]["campaign_id"] != evidence["request"]["campaign_id"]
        ):
            raise Conflict("Кампания или кабинет заказа изменились. Повторите сверку")
        if fresh.posting["yandex"]["status"] != "PROCESSING" or fresh.posting["yandex"]["substatus"] not in (
            "STARTED",
            "READY_TO_SHIP",
        ):
            raise Conflict("Яндекс Маркет изменил состояние заказа. Повторите сверку")
        if not policy.compatible(
            fresh, evidence["baseline"], evidence["requirements"], policy.requirements(manifest, fresh)
        ) or not yandex_policy.fresh_matches(fresh, evidence["baseline"], evidence["request"]):
            raise Conflict("Товары, данные экземпляров или грузоместа изменились в Яндекс Маркете")
        payload = evidence["request"]
        status = (
            client.status(manifest.posting_number)
            if any(yandex_policy.mark_of(e) for p in payload["products"] for e in p["exemplars"])
            else {"items": []}
        )
        passed, errors, _ = yandex_policy.checked(
            fresh, payload, evidence["requirements"], evidence["unit_ids"], status
        )
        if evidence.get("local_only"):
            passed, _ = yandex_policy.local_completion(
                fresh, payload, evidence["requirements"], evidence["unit_ids"], status
            )
        if not passed or errors:
            raise Conflict("Дождитесь подтверждения Честного знака, ГТД и грузомест Яндекс Маркета")
        observed = client.get_shipment(manifest.posting_number)
        if (
            observed is None
            or observed.source != fresh.source
            or next((r.value for r in observed.references if r.kind == "layout_digest"), None)
            != fresh.posting["yandex"]["layout_digest"]
        ):
            raise Conflict("Раскладка Яндекс Маркета изменилась во время проверки")
        return fresh, observed

    @staticmethod
    def check_wildberries_dispatch(client, manifest, evidence):
        from .wildberries_jobs import check_evidence

        return check_evidence(client, manifest, evidence)

    def check_avito_dispatch(self, client, manifest, evidence):
        fresh = client.discover(manifest.posting_number)
        old = evidence["baseline"].get("native", {})
        native = fresh.posting["avito"]
        if (
            fresh.source.account_id != manifest.account_id
            or fresh.source.marketplace != "avito"
            or fresh.posting_number != manifest.posting_number
            or native["internal_id"] != old.get("internal_id")
            or not policy.compatible(
                fresh, evidence["baseline"], evidence["requirements"], policy.requirements(manifest, fresh)
            )
            or evidence["has_fields"]
        ):
            raise Conflict("Авито изменил состав или требования заказа. Повторите сверку")
        # Explicitly forbid any external CIS/GTD claim for this adapter.
        if any(p.get("is_mandatory_mark_needed") or p.get("is_gtd_needed") for p in fresh.products):
            raise Conflict("Дополнительные данные Авито нужно передать в кабинете площадки")
        from .jobs import InstanceJobs

        InstanceJobs._posting_matches(fresh.posting, manifest)
        observed = client.get_shipment(manifest.posting_number)
        if (
            observed is None
            or observed.source != fresh.source
            or observed.source_status != native["status"]
            or {i.source_line_id: i.quantity for i in observed.items}
            != {p["product_id"]: p["quantity"] for p in fresh.products}
        ):
            raise Conflict("Авито изменил заказ во время сверки. Повторите проверку")
        return fresh, observed

    def dispatch_evidence(self, tx, context_id, manifest, *, allow_local=False):
        """Trusted backend port: current, confirmed full data; never an API projection."""
        row = self._context(tx, context_id)
        self._guard_context(row, manifest)
        view = self.view(tx, context_id, manifest)
        local_only = allow_local and view.get("can_complete_sticker", False)
        if not view["can_verify"] and not local_only:
            raise Conflict("Сначала дождитесь подтверждения Честного знака и ГТД")
        fingerprint, details, marks = self._fingerprint(tx, row)
        snapshot = self._open(row.encrypted_snapshot)
        requirements_only = snapshot.get("requirements_only", False)
        untracked_units = {}
        if requirements_only:
            items = {item.item_id: policy.product_key(item) for item in manifest.items}
            untracked_units = {
                str(unit.unit_id): {"product_id": items[unit.item_id], "value": {}}
                for unit in self.orders.packing_plan(tx, manifest)
            }
        return fingerprint, {
            "baseline": snapshot,
            "requirements": row.requirements,
            "request": None if requirements_only else self._request(row, details, marks),
            "untracked_units": untracked_units,
            "unit_ids": {(d.product_id, d.exemplar_id): str(d.unit_id) for d in details},
            "has_fields": self._has_fields(row),
            "local_only": local_only,
        }

    def freeze_dispatch(self, tx, context_id, manifest):
        from .splitting import freeze

        return freeze(self, tx, context_id, manifest)

    def open_dispatch(self, sealed):
        from .splitting import thaw

        return thaw(self, sealed)

    def prove_split(self, client, evidence, groups, snapshots):
        from .splitting import prove

        return prove(self, client, evidence, groups, snapshots)

    def accept_split(self, tx, children, proofs, source):
        from .splitting import accept

        return accept(self, tx, children, proofs, source)

    @staticmethod
    def split_products(evidence, groups):
        from .splitting import expected_units

        expected = expected_units(evidence)
        return [
            {
                "products": [
                    {"product_id": int(key), "quantity": count}
                    for key, count in sorted(Counter(expected[uid]["product_id"] for uid in group).items())
                ]
            }
            for group in groups
        ]

    def completed_split_view(self, tx, context_id, lines):
        req = self._context(tx, context_id).requirements
        return {
            "status": "accepted",
            "can_verify": True,
            "message": "",
            "pending_unit_id": None,
            "items": {
                str(line.item_id): {
                    "cis": req.get(next((v for k, v in line.references if k == "sku"), ""), {}).get(
                        "cis", False
                    ),
                    "mark_status": "accepted",
                    "units": [],
                }
                for line in lines
            },
        }

    @staticmethod
    def check_dispatch(client, manifest, evidence):
        """Fresh requirements and exact values are required immediately before ship."""
        if evidence["baseline"].get("requirements_only"):
            fresh = client.discover(manifest.posting_number, allow_requirements_only=True)
            req = policy.requirements(manifest, fresh)
            if (
                fresh.posting_number != manifest.posting_number
                or fresh.source.account_id != manifest.account_id
                or fresh.source.marketplace != "ozon"
                or evidence["baseline"].get("multi_box_qty") is not None
                and fresh.multi_box_qty is not None
                and evidence["baseline"]["multi_box_qty"] != fresh.multi_box_qty
                or any(
                    r["cis"] or r["gtd"] or r["extra"] or r["unknown"] or r["unsupported_missing"]
                    for r in req.values()
                )
                or any(
                    unit.get("marks") or unit.get("gtd") or unit.get("rnpt") or unit.get("weight")
                    for product in fresh.products
                    for unit in product["exemplars"]
                )
            ):
                raise Conflict("Ozon изменил требования или данные экземпляров. Повторите сверку")
            return fresh.posting
        fresh = client.discover(manifest.posting_number)
        baseline, req, payload = evidence["baseline"], evidence["requirements"], evidence["request"]
        if (
            fresh.posting_number != manifest.posting_number
            or fresh.source.account_id != manifest.account_id
            or fresh.source.marketplace != "ozon"
        ):
            raise Conflict("Получен ответ другого отправления или кабинета")
        if not policy.compatible(fresh, baseline, req, policy.requirements(manifest, fresh)):
            raise Conflict("Ozon изменил требования или экземпляры. Повторите проверку данных")
        if fresh.multi_box_qty != baseline.get("multi_box_qty") or not all(
            policy.same_unit(got, want, check_id=True)
            for product in fresh.products
            for got, want in zip(
                product["exemplars"],
                next(
                    p["exemplars"]
                    for p in payload["products"]
                    if str(p["product_id"]) == str(product["product_id"])
                ),
                strict=True,
            )
        ):
            raise Conflict("Данные экземпляров изменились в Ozon. Повторите проверку данных")
        posting = client.posting(manifest.posting_number)
        if evidence["has_fields"]:
            passed, errors, _ = policy.checked_status(
                client.status(manifest.posting_number), payload, req, evidence["unit_ids"]
            )
            if (
                not passed
                or errors
                or posting.get("status") == "awaiting_deliver"
                and posting.get("substatus") != "ship_failed"
                and not policy.applied(posting, payload)
            ):
                raise Conflict("Ozon не подтвердил текущие данные Честного знака и ГТД")
        return posting

    def recheck(self, tx, context_id):
        row = self._context(tx, context_id)
        fingerprint, _, _ = self._fingerprint(tx, row)
        batch = tx.scalar(
            select(Submission)
            .where(Submission.context_id == row.id, Submission.fingerprint == fingerprint)
            .with_for_update()
        )
        if batch is None or batch.status not in (
            "checking",
            "uncertain",
            "rejected",
            "retryable",
            "not_recorded",
        ):
            raise Conflict("Нет незавершённой передачи для проверки")
        job = tx.get(Job, batch.job_id)
        if job.status in ("pending", "running") and not (
            job.status == "running"
            and job.lease_until <= datetime.now(UTC)
            and job.attempts >= job.max_attempts
        ):
            return
        batch.job_id = enqueue(
            tx, "instances.submit", "instances.recheck:" + str(uuid4()), {"batch_id": str(batch.id)}
        )
        tx.get(Job, batch.job_id).max_attempts = 30
        batch.status, batch.error = "checking", None

    def input_error(self, tx, context_id, unit_id, field):
        row = self._context(tx, context_id)
        detail = tx.get(UnitDetail, unit_id)
        if detail is not None and detail.shipment_id == row.shipment_id:
            detail.input_errors = sorted(set(detail.input_errors) | {field})

    def perform(self, job, *, observation=None):
        from .jobs import InstanceJobs

        InstanceJobs(self).perform(job, observation=observation)


__all__ = ["InstanceData"]
