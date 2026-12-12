"""The eDBS API only returns composition while a task is new or after it closes."""

from collections import defaultdict

from sqlalchemy import select

from pack_v2.integrations.reading import ExternalReference as Ref
from pack_v2.integrations.reading import LineSnapshot, ShipmentSnapshot

from .models import OrderRef, Shipment, ShipmentItem, ShipmentRef


def return_link(tx, account_id, number, srid, items):
    """Match one assignment in this account and recheck the product before releasing markings."""
    if not srid or len(items) != 1:
        return None, None
    rows = tx.execute(
        select(Shipment.order_id, Shipment.id, ShipmentItem.references, ShipmentRef.value)
        .join(OrderRef, OrderRef.order_id == Shipment.order_id)
        .join(ShipmentItem, ShipmentItem.shipment_id == Shipment.id)
        .join(ShipmentRef, ShipmentRef.shipment_id == Shipment.id)
        .where(
            Shipment.account_id == account_id,
            OrderRef.kind == "wb_rid",
            OrderRef.value == srid,
            ShipmentItem.source_present.is_(True),
            ShipmentRef.kind == "posting_number",
            ShipmentRef.authoritative.is_(True),
        )
        .limit(2)
    ).all()
    if len(rows) != 1:
        return None, None
    order_id, shipment_id, refs, posting = rows[0]
    expected = {(ref["kind"], ref["value"]) for ref in refs}
    returned = {tuple(pair) for pair in items[0]["references"]}
    if (number and posting != number) or not returned or not returned.issubset(expected):
        return None, None
    return order_id, shipment_id


def saved_shipments(tx, source, numbers):
    pairs = list(
        tx.execute(
            select(ShipmentRef.value, Shipment)
            .join(Shipment, Shipment.id == ShipmentRef.shipment_id)
            .where(
                ShipmentRef.account_id == source.account_id,
                ShipmentRef.kind == "posting_number",
                ShipmentRef.authoritative.is_(True),
                ShipmentRef.value.in_(numbers),
            )
        )
    )
    ids = [shipment.id for _, shipment in pairs]
    order_ids = [shipment.order_id for _, shipment in pairs]
    shipments, orders, lines = {}, {}, {}
    for ref in tx.scalars(select(ShipmentRef).where(ShipmentRef.shipment_id.in_(ids))):
        shipments.setdefault(ref.shipment_id, []).append(
            Ref(ref.kind, ref.value, ref.authoritative, (ref.origins or [""])[0])
        )
    for ref in tx.scalars(select(OrderRef).where(OrderRef.order_id.in_(order_ids))):
        orders.setdefault(ref.order_id, []).append(Ref(ref.kind, ref.value, ref.authoritative))
    for line in tx.scalars(
        select(ShipmentItem).where(ShipmentItem.shipment_id.in_(ids), ShipmentItem.source_present.is_(True))
    ):
        lines.setdefault(line.shipment_id, []).append(
            LineSnapshot(
                line.source_line_id,
                tuple(Ref(r["kind"], r["value"]) for r in line.references),
                line.name,
                line.quantity,
                line.price,
                line.currency,
                tuple(line.required_fields),
                tuple(line.optional_fields),
                frozenset({"name", "article"}),
            )
        )
    return {
        number: ShipmentSnapshot(
            source=source,
            source_id=number,
            order_references=tuple(orders[row.order_id]),
            references=tuple(shipments[row.id]),
            source_status=row.source_status,
            source_substatus=row.source_substatus,
            state=row.state,
            transition_failed=row.transition_failed,
            items=tuple(lines[row.id]),
            deadline=row.deadline,
            processing_started_at=row.processing_started_at,
            warehouse_id=row.warehouse_id,
            warehouse_name=row.warehouse_name,
            parent_reference=None,
            related_references=(),
            package_count_hint=row.package_count_hint,
            fields_present=frozenset({"substatus", "deadline"}),
            requirements_complete=row.requirements_complete,
            observed_at=row.observed_at,
        )
        for number, row in pairs
        if row.id in lines
    }


def item_offer_ids(tx, catalog, lines, *, all_wb=False):
    """Expose cards loaded after the order without changing the assignment's packing basis."""
    result = {line.id: line.offer_id for line in lines if line.offer_id}
    missing = defaultdict(dict)
    for line in lines:
        refs = line.references
        if not line.offer_id and (all_wb or any(ref["kind"] == "wb_barcode" for ref in refs)):
            missing[line.account_id][line.id] = tuple(Ref(ref["kind"], ref["value"]) for ref in refs)
    for account_id, items in missing.items():
        result.update(
            (key, match.offer_id)
            for key, match in catalog.match_offers(tx, account_id, items).items()
            if match.offer_id
        )
    return result
