from datetime import UTC, datetime

from pack_v2.infrastructure.models import AuditEvent
from pack_v2.integrations.reading import ReadError
from pack_v2.shared.errors import Conflict

EXPECTED = {"ready": "new", "dispatch": "confirm", "receive": "deliver", "reject": "deliver"}
TARGET = {"ready": "confirm", "dispatch": "deliver", "receive": "receive", "reject": "reject"}


def run(service, job, action, started, source, manifest):
    def evidence(tx, row, actor, source, manifest):
        return service.assembly.completed_dispatch_evidence(tx, manifest, source.credential_revision)

    def accepted(observed):
        if observed is None:
            return False
        return (
            observed.source_status == TARGET[action]
            and (observed.state != "cancelled" or action == "reject")
            or action in ("ready", "dispatch")
            and observed.source_status == "receive"
            or action == "ready"
            and observed.state == "in_delivery"
        )

    def finish(observed):
        def accept(tx, row, actor, source, manifest):
            service.orders.packing_observe(tx, source, observed)
            service._success(tx, job, row)

        service.write(job, accept)

    with service.connections.instance_client(source) as client:
        observed = client.get_shipment(manifest.posting_number, dates=False)
        if observed is None:
            raise Conflict("Wildberries не подтвердил задание")
        if accepted(observed):
            finish(observed)
            return
        if observed.source_status != EXPECTED[action] or observed.state == "cancelled":
            raise Conflict("Статус задания Wildberries не допускает выбранное действие")
        if not started:
            current_proof = None
            if action == "ready":
                fresh = client.discover(manifest.posting_number)
                if any(p["required_fields"] for p in fresh.products):
                    raise Conflict("У задания есть дополнительные данные. Откройте его в разделе «Сборка»")
            elif action == "dispatch":
                current_proof, confirmed = service.write(job, evidence)
                service.instances.check_wildberries_dispatch(client, manifest, confirmed)

            def intent(tx, row, actor, source, manifest):
                if row.started_at:
                    raise Conflict("Операция уже передана Wildberries")
                service.guard_mutation(tx, row, manifest)
                if action == "dispatch" and evidence(tx, row, actor, source, manifest)[0] != current_proof:
                    raise Conflict("Данные сборки изменились. Повторите проверку")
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
                return (
                    service.connections.order_box.open(row.encrypted_confirmation).decode("ascii")
                    if row.encrypted_confirmation
                    else None
                )

            code = service.write(job, intent)
            try:
                client.transition(TARGET[action], manifest.posting_number, code=code)
            except ReadError as failure:
                if failure.status is not None and 400 <= failure.status < 500:
                    service.write(job, lambda tx, row, *_: setattr(row, "started_at", None))
                raise
            observed = client.get_shipment(manifest.posting_number, dates=False)
            if accepted(observed):
                finish(observed)
                return
    service.finish(job, "Ждём подтверждения операции Wildberries", retry=True)
