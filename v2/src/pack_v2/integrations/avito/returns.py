"""Disappearance of a return is never proof of receipt."""

from pack_v2.integrations.returns import ReturnSnapshot

from .transport import error, text


def normalize(client, raw):
    shipment = client.shipment(raw)
    if raw["status"] != "on_return":
        raise error("invalid_response")
    policy, delivery = raw.get("returnPolicy") or {}, raw.get("delivery") or {}
    if not isinstance(policy, dict):
        raise error("invalid_response")
    status = policy.get("returnStatus") or "unknown"
    state = {
        "ready_to_pickup": "pickup",
        "ready_for_pickup": "pickup",
        "in_transit": "transit",
        "self_return": "pickup",
    }.get(status, "unknown")
    terminal = policy.get("terminalInfo") or delivery.get("terminalInfo") or {}
    if not isinstance(terminal, dict):
        raise error("invalid_response")
    # Only a known pickup terminal address, never buyerInfo or recursive address extraction.
    place = text(terminal["address"], 500) if terminal.get("address") else None
    codes = [str(raw["id"]), shipment.source_id]
    codes.extend(ref.value for ref in shipment.references if ref.kind == "label_barcode")
    if policy.get("trackingNumber"):
        codes.append(text(policy["trackingNumber"], 512))
    lines = tuple(
        {
            "id": i.source_line_id,
            "name": i.name,
            "article": next((r.value for r in i.product_references if r.kind == "article"), i.source_line_id),
            "quantity": i.quantity,
            "references": [[r.kind, r.value] for r in i.product_references],
        }
        for i in shipment.items
    )
    return ReturnSnapshot(
        client.source,
        "order:" + str(raw["id"]),
        shipment.source_id,
        shipment.source_id,
        str(raw["id"]),
        None,
        text(status, 100),
        {
            "ready_to_pickup": "Готов к выдаче",
            "ready_for_pickup": "Готов к выдаче",
            "in_transit": "Возврат в пути",
            "self_return": "Самостоятельный возврат",
        }.get(status, status),
        state,
        lines,
        tuple(dict.fromkeys(codes)),
        place,
        None,
        None,
        None,
        shipment.observed_at,
    )
