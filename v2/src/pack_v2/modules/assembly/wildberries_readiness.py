from datetime import UTC, datetime

from pack_v2.infrastructure.jobs import Queue
from pack_v2.infrastructure.models import AuditEvent
from pack_v2.integrations.reading import ReadError
from pack_v2.shared.errors import Conflict

WAITING = "Ждём подтверждения сборки Wildberries"


def run(service, job, source, manifest, evidence, started, cancelled):
    with service.connections.instance_client(source) as client:
        observed = service.instances.check_wildberries_dispatch(client, manifest, evidence)
        if observed.source_status == "new" and not started:
            if cancelled:
                raise Conflict("Локальная сборка отменена")

            def intent(tx, row, session, *_):
                if session.status == "cancelled" or row.ship_started_at:
                    raise Conflict("Сборка отменена или уже передаётся")
                row.ship_started_at, row.send_count = datetime.now(UTC), row.send_count + 1
                tx.add(
                    AuditEvent(
                        kind="assembly_ship_started",
                        subject_id=row.id,
                        details={"shipment_id": str(row.shipment_id), "marketplace": source.marketplace},
                    )
                )

            service.write(job, intent)
            try:
                client.transition("confirm", manifest.posting_number)
            except ReadError as failure:
                if failure.status is not None and 400 <= failure.status < 500:
                    service.write(job, lambda tx, row, *_: setattr(row, "ship_started_at", None))
                raise
            observed = service.instances.check_wildberries_dispatch(client, manifest, evidence)
    if observed.source_status != "confirm" or observed.state != "awaiting_dispatch":
        service.fail(job, WAITING, retry=True)
        return

    def accept(tx, row, session, source, *_):
        service.orders.packing_observe(tx, source, observed)
        if service.documents:
            service.documents.request(tx, source, row.shipment_id, retry=True, assembly_ready=True)
        row.status, row.finished_at, row.error = "accepted", datetime.now(UTC), None
        service.confirmed(tx, session)
        Queue.finish_in(tx, job)
        tx.add(
            AuditEvent(
                kind="assembly_readiness_confirmed",
                subject_id=row.id,
                details={"shipment_id": str(row.shipment_id), "marketplace": source.marketplace},
            )
        )

    service.write(job, accept)
