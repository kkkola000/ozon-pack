"""Exact Avito IDs; order aliases never become product barcodes."""

import time
from datetime import UTC, datetime
from decimal import Decimal

from pack_v2.integrations.reading import (
    WORKING_STATES,
    LineSnapshot,
    OfferSnapshot,
    ReadPage,
    ShipmentSnapshot,
)
from pack_v2.integrations.reading import (
    ExternalReference as Ref,
)
from pack_v2.integrations.returns import moment

from .transport import ITEMS, ORDERS, AvitoTransport, error, identifier, text

STATUSES = {
    "on_confirmation": "awaiting_assembly",
    "ready_to_ship": "awaiting_dispatch",
    "in_transit": "in_delivery",
    "delivered": "delivered",
    "canceled": "cancelled",
}


def actions(raw):
    values = raw.get("availableActions", [])
    if values is None:
        values = []
    if not isinstance(values, list) or len(values) > 100:
        raise error("incomplete")
    out = []
    for value in values:
        if not isinstance(value, dict) or type(value.get("required")) is not bool:
            raise error("invalid_response")
        out.append((text(value.get("name"), 64), value["required"]))
    if len({k for k, _ in out}) != len(out):
        raise error("invalid_response")
    return tuple(sorted(out))


def count(value):
    if type(value) is not int or not 1 <= value <= 1000:
        raise error("invalid_response")
    return value


class AvitoReadAdapter:
    def __init__(self, source, credentials, *, transport=None, resolver=None, wait=time.sleep):
        if source.marketplace != "avito":
            raise ValueError("Wrong marketplace")
        self.source, self.resolver, self.wait = source, resolver, wait
        self.http = AvitoTransport(credentials, transport=transport)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.http.close()

    def order_pages(self, statuses=None, *, cursor="", since=None):
        if cursor and (not cursor.isascii() or not cursor.isdigit() or int(cursor) < 1):
            raise error("pagination")
        start = int(cursor or "1")
        seen = set()
        for page in range(start, start + 1000):
            params = [("page", str(page)), ("limit", "20")]
            params.extend(("statuses", status) for status in statuses or ())
            if since is not None:
                params.append(("dateFrom", str(int(since.timestamp()))))
            data = self.http.read(ORDERS, params)
            rows, more = data.get("orders"), data.get("hasMore")
            if not isinstance(rows, list) or len(rows) > 20 or type(more) is not bool or more and not rows:
                raise error("incomplete")
            ids = [identifier(row.get("id")) for row in rows]
            if len(set(ids)) != len(ids) or any(key in seen for key in ids):
                raise error("pagination")
            seen.update(ids)
            yield rows, str(page + 1) if more else None
            if not more:
                return
        raise error("pagination")

    def iter_catalog(self, *, cursor=""):
        if cursor and (not cursor.isascii() or not cursor.isdigit() or int(cursor) < 1):
            raise error("pagination")
        seen = set()
        for page in range(int(cursor or "1"), 501):
            if page > int(cursor or "1"):
                self.wait(2.5)  # /core/v1/items: 25 requests per minute.
            data = self.http.read(ITEMS, {"page": page, "per_page": 99, "status": "active"})
            values = data.get("resources")
            if not isinstance(values, list) or len(values) > 99:
                raise error("incomplete")
            snapshots = []
            for row in values:
                key = identifier(row.get("id"))
                if key in seen:
                    raise error("pagination")
                seen.add(key)
                snapshots.append(
                    OfferSnapshot(
                        self.source,
                        key,
                        (Ref("product_id", key, True), Ref("sku", key), Ref("offer_id", key)),
                        text(row.get("title"), 500),
                        key,
                        (),
                        None,
                        False,
                        frozenset({"name", "article", "archived", "barcodes"}),
                        datetime.now(UTC),
                    )
                )
            last = len(values) < 99
            yield ReadPage(self.source, "catalog", tuple(snapshots), None if last else str(page + 1), last)
            if last:
                return
        raise error("pagination")

    def shipment(self, raw):
        if not isinstance(raw, dict):
            raise error("invalid_response")
        internal, number = identifier(raw.get("id")), identifier(raw.get("marketplaceId"))
        status = text(raw.get("status"), 64)
        values = raw.get("items")
        if not isinstance(values, list) or not 1 <= len(values) <= 1000:
            raise error("incomplete")
        lines, seen = [], set()
        for item in values:
            key = identifier(item.get("avitoId"))
            if key in seen:
                raise error("invalid_response")
            seen.add(key)
            amount = (item.get("prices") or {}).get("price")
            if amount is not None:
                try:
                    amount = Decimal(str(amount))
                    if not amount.is_finite() or not 0 <= amount < Decimal("1e14"):
                        raise ValueError()
                except (ValueError, ArithmeticError):
                    raise error("invalid_response") from None
            refs = [Ref("product_id", key), Ref("offer_id", key), Ref("sku", key), Ref("item_id", key)]
            # Seller article is informational and can differ from the immutable announcement ID.
            if item.get("id"):
                refs.append(Ref("article", text(str(item["id"]))))
            lines.append(
                LineSnapshot(
                    key,
                    tuple(refs),
                    text(item.get("title"), 500),
                    count(item.get("count")),
                    amount,
                    "RUB" if amount is not None else None,
                    (),
                    (),
                    frozenset({"name", "price", "currency", "article", "requirements"}),
                )
            )
        delivery, schedules = raw.get("delivery") or {}, raw.get("schedules") or {}
        if not isinstance(delivery, dict) or not isinstance(schedules, dict):
            raise error("invalid_response")
        refs = [Ref("posting_number", number, True), Ref("avito_order_id", internal, True)]
        # Replacement of any of these aliases invalidates a previously generated label.
        for field in ("dispatchNumber", "trackingNumber"):
            if delivery.get(field):
                refs.append(Ref("label_barcode", text(delivery[field], 512), origin="avitoDelivery"))
        refs.append(Ref("label_barcode", number, origin="avitoDelivery"))
        warehouse = delivery.get("serviceName")
        deadline = schedules.get("shipTill") or schedules.get("confirmTill")
        parsed = moment(deadline)
        if deadline and parsed is None:
            raise error("invalid_response")
        # availableActions are checked again immediately before confirm, never inferred from status.
        actions(raw)
        return ShipmentSnapshot(
            self.source,
            number,
            (Ref("order_id", internal, True), Ref("order_number", number)),
            tuple(refs),
            status,
            None,
            STATUSES.get(status, "unknown"),
            False,
            tuple(sorted(lines, key=lambda line: line.source_line_id)),
            parsed,
            moment(raw.get("createdAt")),
            None,
            text(warehouse, 200) if warehouse else None,
            None,
            (),
            1,
            frozenset(
                {
                    "substatus",
                    "deadline",
                    "warehouse_id",
                    "warehouse_name",
                    "parent",
                    "related",
                    "package_count_hint",
                    "reference:avitoDelivery",
                }
            ),
            True,
            datetime.now(UTC),
        )

    def raw_order(self, number):
        number = identifier(number)
        internal = self.resolver(self.source.account_id, number) if self.resolver else None
        data = self.http.read(ORDERS, [("ids", internal or number), ("page", "1"), ("limit", "20")])
        rows = data.get("orders")
        if not isinstance(rows, list) or len(rows) > 1 or data.get("hasMore") is not False:
            raise error("invalid_response")
        if not rows:
            return None
        row = rows[0]
        if identifier(row.get("id")) != (internal or number):
            raise error("invalid_response")
        if internal and identifier(row.get("marketplaceId")) != number:
            raise error("invalid_response")
        self.shipment(row)
        return row

    def get_shipment(self, posting_number):
        raw = self.raw_order(posting_number)
        return self.shipment(raw) if raw else None

    def find_shipment_by_barcode(self, barcode):
        # Exact comparisons only, scoped to this account. Never strip letters/punctuation.
        found = []
        for rows, _ in self.order_pages(("on_confirmation", "ready_to_ship")):
            for row in rows:
                snap = self.shipment(row)
                if barcode in {snap.source_id, str(row["id"]), *(r.value for r in snap.references)}:
                    found.append(snap)
        if len(found) > 1:
            from pack_v2.shared.errors import Conflict

            raise Conflict("Этот код соответствует нескольким заказам Авито. Выберите заказ")
        return found[0] if found else None

    def iter_shipments(self, since, until, *, cursor="", states=WORKING_STATES):
        statuses = tuple(native for native, state in STATUSES.items() if state in states) if states else None
        # dateFrom is creation time. Keep older waiting orders, bound the dedicated delivery read.
        start = since if states is None or states == ("in_delivery",) else None
        for rows, following in self.order_pages(statuses, cursor=cursor, since=start):
            snapshots = tuple(self.shipment(row) for row in rows)
            if len({s.source_id for s in snapshots}) != len(snapshots):
                raise error("pagination")
            if states is None:
                # The API only supplies dateFrom. Enforce the requested upper bound locally.
                snapshots = tuple(
                    s
                    for s in snapshots
                    if s.processing_started_at is None or s.processing_started_at <= until
                )
            yield ReadPage(self.source, "shipments", snapshots, following, following is None)

    def iter_returns(self, since, until):
        from .returns import normalize

        # No creation-date window: a return can appear months after purchase.
        for rows, following in self.order_pages(("on_return",)):
            yield ReadPage(
                self.source,
                "returns",
                tuple(normalize(self, row) for row in rows),
                following,
                following is None,
            )
