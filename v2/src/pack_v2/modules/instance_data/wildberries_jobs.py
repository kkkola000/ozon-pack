from pack_v2.integrations.reading import ReadError
from pack_v2.integrations.wildberries.instances import CIS_ACCEPTED, CIS_ERRORS
from pack_v2.modules.marking.public import Marking
from pack_v2.shared.errors import Conflict

from . import policy


def _value(meta, key):
    return meta.get(key, {}).get("value") or None


def _decision(meta, key):
    return meta.get(key, {}).get("decision")


def _marks_match(left, right):
    return left == right or bool(left and right and Marking.equivalent(left, right))


def evidence_matches(meta, desired):
    mark = next((m["mark"] for m in desired["marks"] if m["mark_type"] == "mandatory_mark"), None)
    if mark and not (_marks_match(_value(meta, "sgtin"), mark) and _decision(meta, "sgtin") in CIS_ACCEPTED):
        return False
    return "gtd" not in desired or (
        _value(meta, "customsDeclaration") == desired["gtd"]
        and _value(meta, "originCountryCode") == desired.get("origin_country")
        and _decision(meta, "customsDeclaration") == "filled"
    )


def check_evidence(client, manifest, evidence):
    fresh, observed, details = client.inspect(manifest.posting_number)
    if not policy.compatible(
        fresh, evidence["baseline"], evidence["requirements"], policy.requirements(manifest, fresh)
    ):
        raise Conflict("Wildberries изменил требования задания. Повторите сверку")
    unit = evidence["request"]["products"][0]["exemplars"][0]
    if not evidence_matches(details, unit):
        raise Conflict("Wildberries не подтвердил сохранённый Честный знак или ДТ")
    return observed


def _mutate(service, job, kind, send, *, guard=None):
    service._intent(job, kind, guard=guard)
    try:
        return send()
    except ReadError as exc:
        if exc.status is not None and 400 <= exc.status < 500:
            service.write(job, lambda tx, row, batch, *_: setattr(batch, kind + "_started_at", None))
        raise


def submit(service, job, saved, customs_started):
    source, manifest, baseline, requirements, _, packet, cis_started, confirm_started = saved
    number = manifest.posting_number
    desired = packet["request"]["products"][0]["exemplars"][0]
    uid = next(iter(packet["unit_ids"].values()))
    mark = next((m["mark"] for m in desired["marks"] if m["mark_type"] == "mandatory_mark"), None)

    def waiting(message):
        service.failed(job, message, retry=True)

    def rejected(field, message, proof):
        service.reject(job, {uid: [field]}, {uid: proof}, message=message)

    with service.s.connections.instance_client(source) as client:
        fresh, observed, meta = client.inspect(number)
        if not policy.compatible(fresh, baseline, requirements, policy.requirements(manifest, fresh)):
            raise Conflict("Wildberries изменил требования задания. Повторите сверку")
        if observed.source_status == "new":
            if not confirm_started:
                _mutate(
                    service,
                    job,
                    "update",
                    lambda: client.transition("confirm", number),
                    guard=service.s.require_live_assembly,
                )
                latest = client.get_shipment(number, dates=False)
                if latest and latest.source_status == "confirm" and latest.state == "awaiting_dispatch":
                    observed = latest
                    meta = client.details(number)
            if observed.source_status != "confirm":
                return waiting("Ждём подтверждения сборки Wildberries")
        if observed.source_status != "confirm" or observed.state != "awaiting_dispatch":
            raise Conflict("Wildberries изменил статус задания. Обновите заказы")

        if confirm_started or manifest.state == "awaiting_assembly":

            def confirmed(tx, row, batch, source, manifest):
                if batch.update_started_at:
                    batch.update_started_at = None
                service.s.orders.packing_observe(tx, source, observed)

            service.write(job, confirmed)
        proof = {}
        if mark:
            current, decision = _value(meta, "sgtin"), _decision(meta, "sgtin")
            if _marks_match(current, mark) and decision in CIS_ACCEPTED:
                proof.update(cis="accepted", cis_status=decision)
            elif cis_started or _marks_match(current, mark) and decision == "pending":
                if decision in CIS_ERRORS and (not current or _marks_match(current, mark)):
                    return rejected(
                        "cis",
                        CIS_ERRORS[decision],
                        {
                            "cis": "rejected",
                            "cis_status": decision,
                            "cis_message": CIS_ERRORS[decision],
                        },
                    )
                return waiting("Wildberries проверяет код маркировки")
            elif _marks_match(current, mark) and decision in CIS_ERRORS:
                return rejected(
                    "cis",
                    CIS_ERRORS[decision],
                    {
                        "cis": "rejected",
                        "cis_status": decision,
                        "cis_message": CIS_ERRORS[decision],
                    },
                )
            else:
                initial = baseline["products"][0]["exemplars"][0]
                previous = packet.get("previous_rejected")
                allowed = (initial, previous["products"][0]["exemplars"][0]) if previous else (initial,)
                if current and not any(
                    _marks_match(current, m["mark"]) for item in allowed for m in item["marks"]
                ):
                    raise Conflict("Честный знак изменён в кабинете Wildberries. Повторите сверку")
                if not 16 <= len(mark) <= 135:
                    return rejected(
                        "cis", "Wildberries принимает код маркировки длиной от 16 до 135 символов", {}
                    )
                if not _mutate(service, job, "set", lambda: client.set_mark(number, mark)):
                    return rejected("cis", "Wildberries отклонил код маркировки", {})
                return waiting("Wildberries проверяет код маркировки")

        if "gtd" in desired:
            current = (_value(meta, "customsDeclaration"), _value(meta, "originCountryCode"))
            wanted = (desired["gtd"], desired["origin_country"])
            if current == wanted and _decision(meta, "customsDeclaration") == "filled":
                proof.update(gtd="accepted", origin_country="accepted")
            elif customs_started:
                return waiting("Wildberries проверяет декларацию на товары")
            else:
                initial = baseline["products"][0]["exemplars"][0]
                previous = packet.get("previous_rejected")
                allowed = (initial, previous["products"][0]["exemplars"][0]) if previous else (initial,)
                if any(current) and not any(
                    current == (unit.get("gtd"), unit.get("origin_country")) for unit in allowed
                ):
                    raise Conflict("Декларация изменена в кабинете Wildberries. Повторите сверку")
                if not _mutate(service, job, "customs", lambda: client.set_customs(number, *wanted)):
                    return rejected(
                        "gtd", "Wildberries отклонил номер ДТ или код страны происхождения", proof
                    )
                return waiting("Wildberries проверяет декларацию на товары")

    service.accept(job, {uid: proof}, observed=observed)
