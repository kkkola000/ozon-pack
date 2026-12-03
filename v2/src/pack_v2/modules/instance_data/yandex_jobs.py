"""Yandex FBS strategy: one durable boxes write followed by exact readback and CIS checks."""

from datetime import UTC, datetime
from uuid import UUID

from pack_v2.infrastructure.models import AuditEvent
from pack_v2.integrations.public import SourceChanged

from . import policy
from . import yandex_policy as yp


def submit(jobs, job, saved):
    source, manifest, baseline, req, signature, packet, started, _ = saved
    payload = packet["request"]
    unit_ids = {tuple(k.split(":")): v for k, v in packet["unit_ids"].items()}
    with jobs.s.connections.instance_client(source) as client:
        fresh = client.discover(manifest.posting_number)
        if fresh.source != source or not policy.compatible(
            fresh, baseline, req, policy.requirements(manifest, fresh)
        ):
            raise SourceChanged("Яндекс Маркет изменил состав или требования. Повторите сверку")
        if fresh.posting["yandex"]["campaign_id"] != payload["campaign_id"]:
            raise SourceChanged("Кампания заказа изменилась. Повторите сверку")
        consistent = yp.fresh_matches(fresh, baseline, payload, after_write=started) or (
            packet.get("previous_rejected")
            and yp.fresh_matches(fresh, packet["previous_rejected"], payload, after_write=started)
        )
        if (
            yp.shape(fresh.posting["yandex"])
            not in (yp.shape(baseline["native"]), yp.shape({"boxes": payload["boxes"]}))
            or not started
            and not consistent
        ):
            raise SourceChanged("Данные или грузоместа изменились в Яндекс Маркете. Повторите сверку")
        if fresh.posting["yandex"]["status"] != "PROCESSING":
            raise SourceChanged("Заказ Яндекс Маркета больше недоступен для передачи данных экземпляров")
        jobs._posting_matches(fresh.posting, manifest)
        has_cis = any(yp.mark_of(e) for p in payload["products"] for e in p["exemplars"])
        status = client.status(manifest.posting_number) if has_cis else {"items": []}
        passed, errors, results = yp.checked(fresh, payload, req, unit_ids, status)
        # A complete status.value can prove the full cryptographic value even when
        # business orders returns only the short CIS. GTD always needs its own readback.
        if passed:
            if not consistent:
                raise SourceChanged("Данные экземпляров изменились в Яндекс Маркете. Повторите сверку")
            observed = client.get_shipment(manifest.posting_number)
            if (
                observed is None
                or observed.source != source
                or next((r.value for r in observed.references if r.kind == "layout_digest"), None)
                != fresh.posting["yandex"]["layout_digest"]
            ):
                raise SourceChanged("Раскладка Яндекс Маркета изменилась во время проверки")
            jobs.accept(job, results, fresh=fresh, observed=observed)
            return
        if started and errors:
            jobs.reject(job, errors, results, yp.message(results))
            return
        if started:
            acknowledged = jobs.write(job, lambda tx, row, batch, *_: bool(batch.set_acknowledged_at))
            if (
                acknowledged
                and consistent
                and fresh.posting["yandex"]["substatus"] == "STARTED"
                and rescan_allowed(results)
            ):

                def retryable(tx, row, batch, *_):
                    from pack_v2.infrastructure.jobs import Queue

                    batch.status, batch.finished_at = "retryable", datetime.now(UTC)
                    batch.field_results = results
                    batch.error = yp.message(results)
                    Queue.finish_in(tx, job)

                jobs.write(job, retryable)
                return
            _pending(jobs, job, results)
            return
        if fresh.posting["yandex"]["substatus"] != "STARTED":
            allowed, local_results = yp.local_completion(fresh, payload, req, unit_ids, status)
            if allowed:

                def local_only(tx, row, batch, *_):
                    from pack_v2.infrastructure.jobs import Queue

                    batch.status, batch.finished_at, batch.error = (
                        "not_recorded",
                        datetime.now(UTC),
                        yp.LOCAL_MESSAGE,
                    )
                    batch.field_results = local_results
                    if jobs.s.documents:
                        jobs.s.documents.request(tx, source, row.shipment_id)
                    tx.add(
                        AuditEvent(
                            kind="yandex_instance_data_not_written",
                            subject_id=batch.id,
                            details={
                                "shipment_id": str(row.shipment_id),
                                "message": "Не записан ЧЗ на маркете",
                            },
                        )
                    )
                    Queue.finish_in(tx, job)

                jobs.write(job, local_only)
                return
            message = (
                "Честный знак нужно передавать в статусе заказа «Ожидает сборки». "
                "Заказ уже ожидает отгрузки; данные сохранены только в панели"
                if has_cis
                else "ГТД нужно передавать в статусе заказа «Ожидает сборки». Данные сохранены только в панели"
            )

            def record(tx, row, batch, *_):
                tx.add(
                    AuditEvent(
                        kind="yandex_instance_data_not_written",
                        subject_id=batch.id,
                        details={
                            "shipment_id": str(row.shipment_id),
                            "message": "Не записан ЧЗ на маркете"
                            if has_cis
                            else "Не записана ГТД на маркете",
                        },
                    )
                )

            jobs.write(job, record)
            jobs.reject(
                job, {uid: ["cis"] if has_cis else ["gtd"] for uid in unit_ids.values()}, results, message
            )
            return
        # A rescan after FAILED/INVALID creates a new immutable batch. Polling an
        # existing uncertain batch never repeats this mutation, even after restart.
        jobs._send(job, client, "set", payload)
    _pending(jobs, job, {})


def rescan_allowed(results):
    states = [v.get("cis_status") for v in results.values() if "cis" in v]
    return (
        bool(states)
        and all(s in (None, "OK", "FAILED", "NOT_ON_VALIDATION") for s in states)
        and any(s != "OK" for s in states)
    )


def _pending(jobs, job, results):
    def save(tx, row, batch, *_):
        batch.field_results = results
        packet = jobs.s._open(batch.encrypted_payload)
        accepted = [
            UUID(a)
            for uid, a in packet["assignments"].items()
            if results.get(uid, {}).get("cis") == "accepted"
        ]
        if accepted:
            jobs.s.marking.transmissions(tx, batch.id, accepted, "accepted")

    jobs.write(job, save)
    jobs.failed(job, yp.message(results), retry=True)
