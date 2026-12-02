"""A code's identity, current assignment and provider acceptance are separate facts."""

import hashlib
import hmac
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert

from pack_v2.infrastructure.models import AuditEvent
from pack_v2.shared.errors import Conflict, DomainError, Forbidden, NotFound

from .codes import equivalent, looks_like, parse
from .models import MarkingAssignment, MarkingTransmission, MarkingUnit


@dataclass(frozen=True)
class UnitBinding:
    account_id: UUID
    order_id: UUID
    shipment_id: UUID
    unit_id: UUID
    allocation_id: UUID
    posting_number: str


@dataclass(frozen=True)
class MarkValue:
    assignment_id: UUID
    unit_id: UUID
    fingerprint: str
    raw: str = field(repr=False)


class Marking:
    @staticmethod
    def release_cancelled(tx, account_id, shipment_id, observed_at):
        rows = list(
            tx.scalars(
                select(MarkingAssignment)
                .where(
                    MarkingAssignment.account_id == account_id,
                    MarkingAssignment.shipment_id == shipment_id,
                    MarkingAssignment.released_at.is_(None),
                )
                .order_by(MarkingAssignment.mark_id)
            )
        )
        for row in rows:
            tx.get(MarkingUnit, row.mark_id, with_for_update=True)
            tx.refresh(row, with_for_update=True)
            if row.released_at is not None:
                continue
            row.released_at, row.release_reason = datetime.now(UTC), "cancelled_before_delivery"
            row.revision += 1
            tx.add(
                AuditEvent(
                    kind="marking_released_cancelled",
                    subject_id=row.id,
                    details={
                        "account_id": str(account_id),
                        "shipment_id": str(shipment_id),
                        "observed_at": observed_at.isoformat(),
                        "revision": row.revision,
                    },
                )
            )

    @staticmethod
    def capture_return(tx, account_id, order_id):
        return [
            {"id": str(row.id), "revision": row.revision, "shipment_id": str(row.shipment_id)}
            for row in tx.scalars(
                select(MarkingAssignment)
                .where(
                    MarkingAssignment.account_id == account_id,
                    MarkingAssignment.order_id == order_id,
                    MarkingAssignment.released_at.is_(None),
                )
                .order_by(MarkingAssignment.mark_id)
            )
        ]

    @staticmethod
    def release_return(tx, account_id, order_id, snapshot, act_id, actor_id):
        row = tx.get(MarkingAssignment, UUID(snapshot["id"]))
        if not row or row.account_id != account_id or row.order_id != order_id:
            return None
        tx.get(MarkingUnit, row.mark_id, with_for_update=True)
        tx.refresh(row, with_for_update=True)
        if row.released_at is not None or row.revision != snapshot["revision"]:
            return None
        row.released_at, row.release_reason = datetime.now(UTC), "return_act"
        row.revision += 1
        tx.add(
            AuditEvent(
                kind="marking_released_return",
                actor_id=actor_id,
                subject_id=row.id,
                details={
                    "account_id": str(account_id),
                    "order_id": str(order_id),
                    "act_id": str(act_id),
                    "shipment_id": str(row.shipment_id),
                    "revision": row.revision,
                },
            )
        )
        return row.unit_id if row.retired_at is None else None

    def __init__(self, box, secret):
        self.box, self.secret = box, secret.encode()

    def _digest(self, value):
        return hmac.new(
            self.secret, json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode(), hashlib.sha256
        ).hexdigest()

    def capture(self, tx, actor_id, binding, raw, *, expected_gtins=(), may_replace=False):
        try:
            parsed = parse(raw)
        except ValueError as error:
            raise DomainError(str(error)) from None
        if expected_gtins and parsed.gtin not in expected_gtins:
            raise DomainError("GTIN Честного знака не соответствует товару")
        identity = self._digest([parsed.gtin, parsed.serial])
        fingerprint = self._digest(parsed.fields)
        tx.execute(
            insert(MarkingUnit)
            .values(
                id=uuid4(),
                identity=identity,
                full_fingerprint=fingerprint,
                gtin=parsed.gtin,
                serial=parsed.serial,
                encrypted_code=self.box.seal(parsed.raw.encode()),
            )
            .on_conflict_do_nothing(index_elements=[MarkingUnit.identity])
        )
        mark = tx.scalar(select(MarkingUnit).where(MarkingUnit.identity == identity).with_for_update())
        if mark.full_fingerprint != fingerprint:
            raise Conflict("У Честного знака с таким GTIN и серийным номером отличаются полные данные")
        occupied = tx.scalar(
            select(MarkingAssignment).where(
                MarkingAssignment.mark_id == mark.id, MarkingAssignment.released_at.is_(None)
            )
        )
        if occupied:
            if occupied.unit_id == binding.unit_id and occupied.shipment_id == binding.shipment_id:
                if occupied.retired_at is None:
                    return occupied.id, False
            else:
                raise Conflict("Данный Честный знак уже используется в заказе: " + occupied.posting_number)
        previous = tx.scalar(
            select(MarkingAssignment)
            .where(
                MarkingAssignment.unit_id == binding.unit_id,
                MarkingAssignment.released_at.is_(None),
                MarkingAssignment.retired_at.is_(None),
            )
            .with_for_update()
        )
        if previous:
            if not may_replace:
                raise Conflict(
                    "К этой единице уже привязан Честный знак. Сначала требуется сверка прежнего кода"
                )
            self.retire(tx, previous.id, actor_id, "replacement_pending")
        if occupied:
            occupied.retired_at = None
            occupied.revision += 1
            tx.add(AuditEvent(actor_id=actor_id, kind="marking_reactivated", subject_id=occupied.id))
            tx.flush()
            return occupied.id, True
        assignment = MarkingAssignment(
            id=uuid4(),
            mark_id=mark.id,
            account_id=binding.account_id,
            order_id=binding.order_id,
            shipment_id=binding.shipment_id,
            unit_id=binding.unit_id,
            allocation_id=binding.allocation_id,
            posting_number=binding.posting_number,
            actor_id=actor_id,
        )
        tx.add(assignment)
        tx.add(
            AuditEvent(
                actor_id=actor_id,
                kind="marking_assigned",
                subject_id=assignment.id,
                details={"shipment_id": str(binding.shipment_id), "unit_id": str(binding.unit_id)},
            )
        )
        tx.flush()
        return assignment.id, True

    def values(self, tx, shipment_id, unit_ids):
        rows = tx.execute(
            select(MarkingAssignment, MarkingUnit)
            .join(MarkingUnit, MarkingUnit.id == MarkingAssignment.mark_id)
            .where(
                MarkingAssignment.shipment_id == shipment_id,
                MarkingAssignment.unit_id.in_(unit_ids),
                MarkingAssignment.released_at.is_(None),
                MarkingAssignment.retired_at.is_(None),
            )
        ).all()
        return {
            a.unit_id: MarkValue(
                a.id, a.unit_id, m.full_fingerprint, self.box.open(m.encrypted_code).decode()
            )
            for a, m in rows
        }

    @staticmethod
    def retire(tx, assignment_id, actor_id, reason):
        """Remove from the current packet; keep the global reservation until proof."""
        row = tx.get(MarkingAssignment, assignment_id, with_for_update=True)
        if row.released_at is not None or row.retired_at is not None:
            return
        row.retired_at = datetime.now(UTC)
        row.revision += 1
        tx.add(
            AuditEvent(
                actor_id=actor_id,
                kind="marking_retired",
                subject_id=row.id,
                details={"reason": reason, "shipment_id": str(row.shipment_id)},
            )
        )
        tx.flush()

    def finalize_replacements(self, tx, shipment_id, assignment_ids, payload):
        """Called only after exact provider acceptance of the complete packet."""
        current = list(
            tx.scalars(
                select(MarkingAssignment).where(
                    MarkingAssignment.id.in_(assignment_ids),
                    MarkingAssignment.shipment_id == shipment_id,
                    MarkingAssignment.retired_at.is_(None),
                    MarkingAssignment.released_at.is_(None),
                )
            )
        )
        native_codes = [
            m["mark"]
            for p in payload["products"]
            for e in p["exemplars"]
            for m in e.get("marks", [])
            if m["mark_type"] == "mandatory_mark"
        ]
        old = tx.execute(
            select(MarkingAssignment, MarkingUnit)
            .join(MarkingUnit, MarkingUnit.id == MarkingAssignment.mark_id)
            .where(
                MarkingAssignment.shipment_id == shipment_id,
                MarkingAssignment.unit_id.in_([a.unit_id for a in current]),
                MarkingAssignment.retired_at.is_not(None),
                MarkingAssignment.released_at.is_(None),
            )
            .with_for_update(of=MarkingAssignment)
        ).all()
        for row, mark in old:
            raw = self.box.open(mark.encrypted_code).decode()
            if any(equivalent(raw, code) for code in native_codes):
                continue
            row.released_at, row.release_reason = datetime.now(UTC), "replacement_confirmed"
            row.revision += 1
            tx.add(
                AuditEvent(
                    kind="marking_released",
                    subject_id=row.id,
                    details={"reason": row.release_reason, "shipment_id": str(shipment_id)},
                )
            )

    @staticmethod
    def accepted(tx, assignment_id):
        if tx.scalar(
            select(AuditEvent.id)
            .where(AuditEvent.kind == "marking_imported_accepted", AuditEvent.subject_id == assignment_id)
            .limit(1)
        ):
            return True
        return (
            tx.scalar(
                select(MarkingTransmission.id)
                .join(MarkingAssignment, MarkingAssignment.id == MarkingTransmission.assignment_id)
                .where(
                    MarkingTransmission.assignment_id == assignment_id,
                    MarkingTransmission.status == "accepted",
                    MarkingTransmission.assignment_revision == MarkingAssignment.revision,
                )
                .limit(1)
            )
            is not None
        )

    def import_legacy(self, tx, binding, code, *, accepted=False, released=False, released_at=None):
        assignment_id, _ = self.capture(tx, None, binding, code)
        row = tx.get(MarkingAssignment, assignment_id)
        if accepted:
            tx.add(
                AuditEvent(
                    kind="marking_imported_accepted",
                    subject_id=assignment_id,
                    details={
                        "shipment_id": str(binding.shipment_id),
                        "message": "Принятие кода перенесено из старой панели; актуальное подтверждение выполняется отдельно",
                    },
                )
            )
        if released:
            row.released_at = released_at or datetime.now(UTC)
            row.release_reason = "legacy_released"
            row.revision += 1
        return assignment_id

    @staticmethod
    def relocate(tx, binding):
        """Only a confirmed split may transfer the reservation of the same physical unit."""
        old = tx.scalar(
            select(MarkingAssignment)
            .where(
                MarkingAssignment.unit_id == binding.unit_id,
                MarkingAssignment.released_at.is_(None),
                MarkingAssignment.retired_at.is_(None),
            )
            .with_for_update()
        )
        if old is None:
            return None
        if old.account_id != binding.account_id or old.order_id != binding.order_id:
            raise Conflict("Нельзя перенести Честный знак в другой заказ или кабинет")
        if old.shipment_id == binding.shipment_id and old.allocation_id == binding.allocation_id:
            return old.id
        old.released_at, old.release_reason = datetime.now(UTC), "shipment_split"
        tx.flush()
        row = MarkingAssignment(
            id=uuid4(),
            mark_id=old.mark_id,
            account_id=binding.account_id,
            order_id=binding.order_id,
            shipment_id=binding.shipment_id,
            unit_id=binding.unit_id,
            allocation_id=binding.allocation_id,
            posting_number=binding.posting_number,
            actor_id=old.actor_id,
        )
        tx.add(row)
        tx.flush()
        tx.add(
            AuditEvent(
                kind="marking_relocated",
                subject_id=row.id,
                details={
                    "previous_assignment_id": str(old.id),
                    "shipment_id": str(row.shipment_id),
                    "unit_id": str(row.unit_id),
                },
            )
        )
        return row.id

    @staticmethod
    def transmissions(tx, batch_id, assignment_ids, status):
        for assignment_id in assignment_ids:
            revision = tx.get(MarkingAssignment, assignment_id).revision
            tx.execute(
                insert(MarkingTransmission)
                .values(
                    id=uuid4(),
                    assignment_id=assignment_id,
                    batch_id=batch_id,
                    status=status,
                    assignment_revision=revision,
                )
                .on_conflict_do_update(
                    index_elements=[MarkingTransmission.assignment_id, MarkingTransmission.batch_id],
                    set_={"status": status, "assignment_revision": revision},
                )
            )

    @staticmethod
    def proven(tx, batch_ids, assignment_ids):
        return set(
            tx.scalars(
                select(MarkingTransmission.assignment_id)
                .join(MarkingAssignment, MarkingAssignment.id == MarkingTransmission.assignment_id)
                .where(
                    MarkingTransmission.batch_id.in_(batch_ids),
                    MarkingTransmission.assignment_id.in_(assignment_ids),
                    MarkingTransmission.status == "accepted",
                    MarkingTransmission.assignment_revision == MarkingAssignment.revision,
                )
            )
        )

    @staticmethod
    def archive_shipments():
        return select(MarkingAssignment.shipment_id)

    def print_candidates(self, tx, actor_id, unit_ids):
        rows = list(
            tx.scalars(
                select(MarkingAssignment)
                .where(
                    MarkingAssignment.unit_id.in_(unit_ids),
                    MarkingAssignment.actor_id == actor_id,
                    MarkingAssignment.released_at.is_(None),
                    MarkingAssignment.retired_at.is_(None),
                )
                .order_by(MarkingAssignment.created_at, MarkingAssignment.id)
            )
        )
        result = []
        for row in rows:
            latest = tx.scalar(
                select(MarkingTransmission)
                .where(
                    MarkingTransmission.assignment_id == row.id,
                    MarkingTransmission.assignment_revision == row.revision,
                )
                .order_by(MarkingTransmission.created_at.desc(), MarkingTransmission.id.desc())
                .limit(1)
            )
            if not latest or latest.status != "rejected":
                result.append(
                    {"id": row.id, "revision": row.revision, "key": f"mark:{row.mark_id}:{row.unit_id}"}
                )
        return result

    def print_source(self, tx, assignment_id, revision=None, *, history=False):
        row = tx.get(MarkingAssignment, assignment_id)
        if row is None:
            raise NotFound("Честный знак не найден")
        if (
            (row.released_at or row.retired_at)
            and not history
            or revision is not None
            and row.revision != revision
        ):
            raise Conflict("Привязка Честного знака изменилась. Обновите список")
        latest = tx.scalar(
            select(MarkingTransmission)
            .where(
                MarkingTransmission.assignment_id == row.id,
                MarkingTransmission.assignment_revision == row.revision,
            )
            .order_by(MarkingTransmission.created_at.desc(), MarkingTransmission.id.desc())
            .limit(1)
        )
        if latest and latest.status == "rejected" and not history:
            raise Conflict("Площадка отклонила Честный знак. Замените код перед печатью")
        mark = tx.get(MarkingUnit, row.mark_id)
        return {
            "id": row.id,
            "revision": row.revision,
            "shipment_id": row.shipment_id,
            "raw": self.box.open(mark.encrypted_code).decode(),
        }

    def archive_search(self, query):
        conditions = []
        if query.isascii() and query.isdigit() and len(query) in (8, 12, 13, 14):
            conditions.append(MarkingUnit.gtin == query.zfill(14))
        elif looks_like(query):
            try:
                parsed = parse(query)
            except ValueError:
                return select(MarkingAssignment.shipment_id).where(False)
            conditions.extend(
                (
                    MarkingUnit.identity == self._digest([parsed.gtin, parsed.serial]),
                    MarkingUnit.full_fingerprint == self._digest(parsed.fields),
                )
            )
        else:
            return select(MarkingAssignment.shipment_id).where(False)
        return (
            select(MarkingAssignment.shipment_id)
            .join(MarkingUnit, MarkingUnit.id == MarkingAssignment.mark_id)
            .where(*conditions)
        )

    @staticmethod
    def archive_counts(tx, shipment_ids):
        return {
            sid: (count, bound)
            for sid, count, bound in tx.execute(
                select(
                    MarkingAssignment.shipment_id,
                    func.count(),
                    func.sum(case((MarkingAssignment.released_at.is_(None), 1), else_=0)),
                )
                .where(MarkingAssignment.shipment_id.in_(shipment_ids))
                .group_by(MarkingAssignment.shipment_id)
            )
        }

    def archive_history(self, tx, shipment_ids, *, reveal=False):
        rows = tx.execute(
            select(MarkingAssignment, MarkingUnit)
            .join(MarkingUnit, MarkingUnit.id == MarkingAssignment.mark_id)
            .where(MarkingAssignment.shipment_id.in_(shipment_ids))
            .order_by(MarkingAssignment.created_at, MarkingAssignment.id)
        ).all()
        transmissions = {}
        for value in tx.scalars(
            select(MarkingTransmission)
            .where(MarkingTransmission.assignment_id.in_([a.id for a, _ in rows]))
            .order_by(MarkingTransmission.created_at, MarkingTransmission.id)
        ):
            transmissions[value.assignment_id] = value
        result = {}
        for assignment, mark in rows:
            transmission = transmissions.get(assignment.id)
            historical = assignment.released_at is not None or assignment.retired_at is not None
            check = (
                transmission.status
                if transmission and (historical or transmission.assignment_revision == assignment.revision)
                else "pending"
            )
            value = {
                "id": str(assignment.id),
                "unit_id": str(assignment.unit_id),
                "revision": assignment.revision,
                "gtin": mark.gtin,
                "serial": mark.serial,
                "binding": "unbound"
                if assignment.released_at
                else "retired"
                if assignment.retired_at
                else "bound",
                "check": check,
                "released_at": assignment.released_at,
                "release_reason": assignment.release_reason,
            }
            if reveal:
                value["code"] = self.box.open(mark.encrypted_code).decode().replace("\x1d", "<GS>")
            result.setdefault(assignment.shipment_id, []).append(value)
        return result

    def release_admin(self, tx, actor, shipment_id, assignment_id, expected_revision):
        if actor.role not in ("owner", "admin"):
            raise Forbidden("Отвязка доступна только администратору")
        row = tx.scalar(
            select(MarkingAssignment).where(
                MarkingAssignment.id == assignment_id, MarkingAssignment.shipment_id == shipment_id
            )
        )
        if row is None:
            raise NotFound("Привязка Честного знака не найдена")
        tx.get(MarkingUnit, row.mark_id, with_for_update=True)
        tx.refresh(row, with_for_update=True)
        if row.released_at is not None:
            return False, row.unit_id, False
        if row.revision != expected_revision:
            raise Conflict("Привязка изменилась. Откройте список Честного знака заново")
        was_current = row.retired_at is None
        row.released_at, row.release_reason = datetime.now(UTC), "manual_admin"
        row.revision += 1
        tx.add(
            AuditEvent(
                actor_id=actor.id,
                kind="marking_released_admin",
                subject_id=row.id,
                details={
                    "shipment_id": str(shipment_id),
                    "unit_id": str(row.unit_id),
                    "revision": row.revision,
                },
            )
        )
        tx.flush()
        return True, row.unit_id, was_current

    def assert_native_import(self, tx, shipment_id, unit_id, raw):
        try:
            parsed = parse(raw)
        except ValueError as error:
            raise DomainError(str(error)) from None
        mark_id = tx.scalar(
            select(MarkingUnit.id).where(MarkingUnit.identity == self._digest([parsed.gtin, parsed.serial]))
        )
        blocked = tx.scalar(
            select(MarkingAssignment.release_reason)
            .where(
                MarkingAssignment.shipment_id == shipment_id,
                MarkingAssignment.unit_id == unit_id,
                MarkingAssignment.mark_id == mark_id,
                MarkingAssignment.release_reason.in_(("manual_admin", "return_act")),
            )
            .limit(1)
        )
        if blocked == "return_act":
            raise Conflict(
                "Честный знак был отвязан по акту возврата. Сверьте прежний код в кабинете площадки перед новой сборкой"
            )
        if blocked:
            raise Conflict(
                "Честный знак был отвязан администратором. Сверьте и удалите прежний код в кабинете Ozon перед новой сборкой"
            )

    @staticmethod
    def equivalent(left, right):
        return equivalent(left, right)

    @staticmethod
    def validate(raw):
        return parse(raw)

    @staticmethod
    def looks_like(raw):
        return looks_like(raw)

    @staticmethod
    def gtins(values):
        result = set()
        for value in values:
            if value.isascii() and value.isdigit() and len(value) in (8, 12, 13, 14):
                expected = (
                    10
                    - sum(int(c) * (3 if i % 2 == 0 else 1) for i, c in enumerate(reversed(value[:-1]))) % 10
                ) % 10
                if expected == int(value[-1]):
                    result.add(value.zfill(14))
        return tuple(sorted(result))


__all__ = ["Marking", "UnitBinding", "MarkValue"]
