"""Durable confirm intent, followed by exact native ready_to_ship readback."""

from datetime import UTC, datetime

from pack_v2.infrastructure.jobs import Queue
from pack_v2.infrastructure.models import AuditEvent
from pack_v2.integrations.public import ReadError
from pack_v2.shared.errors import Conflict

WAITING = "Авито обрабатывает сборку. Ожидаем подтверждения готовности к отгрузке"


def run(service, job, source, manifest, evidence, started, cancelled):
    with service.connections.instance_client(source) as client:
        fresh, observed = service.instances.check_avito_dispatch(client, manifest, evidence)
    native = fresh.posting["avito"]
    if native["status"] == "ready_to_ship":

        def accept(tx, row, session, source, manifest, evidence):
            service.orders.packing_observe(tx, source, observed)
            if service.documents:
                service.documents.request(tx, source, row.shipment_id, retry=True)
            row.status, row.finished_at, row.error = "accepted", datetime.now(UTC), None
            if session.status != "cancelled":
                session.status, session.finished_at, session.message = "ready", datetime.now(UTC), None
                session.revision += 1
                if service.on_complete:
                    service.on_complete(tx, session)
            Queue.finish_in(tx, job)
            tx.add(
                AuditEvent(
                    kind="assembly_readiness_confirmed",
                    subject_id=row.id,
                    details={"shipment_id": str(row.shipment_id), "marketplace": "avito"},
                )
            )

        service.write(job, accept)
        return
    if started:
        service.fail(job, WAITING, retry=True)
        return
    if cancelled:
        raise Conflict("Локальная сборка отменена до передачи запроса Авито")
    if native["status"] != "on_confirmation" or "confirm" not in [a[0] for a in native["actions"]]:
        raise Conflict("Авито не разрешает подтверждение этого заказа")

    def intent(tx, row, session, *_):
        if session.status == "cancelled" or row.ship_started_at:
            raise Conflict("Повторная передача готовности без сверки запрещена")
        row.ship_started_at, row.send_count, row.retry_allowed = datetime.now(UTC), row.send_count + 1, False
        tx.add(
            AuditEvent(
                kind="assembly_ship_started",
                subject_id=row.id,
                details={"shipment_id": str(row.shipment_id), "marketplace": "avito"},
            )
        )

    payload = {
        "posting_number": manifest.posting_number,
        "internal_id": native["internal_id"],
        "products": fresh.posting["products"],
    }
    with service.connections.shipping_client(source) as client:
        if not client.prepare(payload):
            service.fail(job, WAITING, retry=True)
            return
        service.write(job, intent)
        try:
            client.ship(payload)
        except ReadError as failure:
            if failure.status is not None and 400 <= failure.status < 500:

                def refused(tx, row, *_):
                    row.ship_started_at, row.retry_allowed = None, True

                service.write(job, refused)
            raise
    service.fail(job, WAITING, retry=True)
