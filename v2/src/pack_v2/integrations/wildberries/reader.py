"""Read eDBS assignments, retaining the saved composition once WB removes it from /new."""

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from pack_v2.integrations.reading import (
    WORKING_STATES,
    LineSnapshot,
    ReadPage,
    ShipmentSnapshot,
)
from pack_v2.integrations.reading import (
    ExternalReference as Ref,
)
from pack_v2.integrations.returns import moment

from .catalog import iter_catalog
from .transport import BASE, CLIENT, DATES, MARKET, NEW, STATUS, WildberriesTransport, error, order_id

STATES = {
    "new": "awaiting_assembly",
    "confirm": "awaiting_dispatch",
    "deliver": "in_delivery",
    "receive": "delivered",
    "reject": "cancelled",
    "cancel": "cancelled",
    "cancel_missed_call": "cancelled",
}
WB_CANCELLED = {
    "canceled",
    "canceled_by_client",
    "declined_by_client",
    "defect",
    "canceled_by_missed_call",
}


def safe_text(value, maximum=256):
    if not isinstance(value, str) or not 1 <= len(value) <= maximum or not value.isprintable():
        raise error()
    return value


def deadline(row):
    if not row or not row.get("dDate") or not row.get("dTimeTo"):
        return None
    try:
        day = datetime.strptime(row["dDate"], "%Y-%m-%d").date()
        end = time.fromisoformat(row["dTimeTo"])
        if end.tzinfo is not None:
            raise ValueError
        return datetime.combine(day, end, ZoneInfo("Europe/Moscow")).astimezone(UTC)
    except (ValueError, TypeError):
        raise error() from None


def status_fields(row):
    errors = row.get("errors")
    if not isinstance(errors, list) or any(not isinstance(item, dict) for item in errors):
        raise error()
    if errors:
        if all(item.get("code") == 404 for item in errors):
            return None
        raise error("invalid_request")
    seller = safe_text(row.get("supplierStatus"), 64)
    wb = safe_text(row.get("wbStatus"), 64)
    state = (
        "cancelled" if wb in WB_CANCELLED else "delivered" if wb == "sold" else STATES.get(seller, "unknown")
    )
    return {
        "source_status": seller,
        "source_substatus": wb,
        "state": state,
        "cancelled_before_delivery": state == "cancelled"
        and seller in ("new", "confirm", "cancel", "cancel_missed_call"),
    }


def delivery_slot(row):
    if not row:
        return {}
    return {
        key: safe_text(row[field], 10)
        for key, field in (("date", "dDate"), ("from", "dTimeFrom"), ("to", "dTimeTo"))
        if row.get(field)
    }


class WildberriesReadAdapter:
    def __init__(self, source, credentials, *, transport=None, resolver=None, wait=None):
        if source.marketplace != MARKET:
            raise ValueError("Wrong marketplace")
        self.source = source
        self.resolver = resolver
        self.http = WildberriesTransport(credentials, transport=transport, **({"wait": wait} if wait else {}))
        self.new = None
        self.new_observed_at = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.http.close()

    def iter_catalog(self, *, cursor=""):
        return iter_catalog(self.http, self.source, cursor=cursor)

    def new_orders(self):
        if self.new is None:
            observed_at = datetime.now(UTC)
            orders = {}
            for row in self.http.rows(NEW):
                if row.get("deliveryType") != "edbs":
                    continue
                key = str(order_id(row.get("id")))
                if key in orders:
                    raise error("pagination")
                orders[key] = row
            self.new, self.new_observed_at = orders, observed_at
        return self.new

    def shipment(self, row, status, date=None, *, observed_at=None):
        number = str(order_id(row.get("id")))
        article = safe_text(row["article"]) if row.get("article") else None
        product = str(order_id(row.get("nmId")))
        codes = row.get("skus")
        meta = row.get("requiredMeta")
        if meta is None:
            meta = []
        options = row.get("options") or {}
        if (
            not isinstance(codes, list)
            or len(codes) > 1000
            or not isinstance(meta, list)
            or len(meta) > 30
            or not isinstance(options, dict)
        ):
            raise error()
        fields = {
            "substatus",
            "processing_started_at",
            "warehouse_id",
            "warehouse_name",
            "package_count_hint",
        }
        if date is not None:
            fields.add("deadline")
        refs = [Ref("posting_number", number, True), Ref("label_barcode", "WB-" + number, origin="edbs")]
        refs.extend(
            Ref("wb_meta", key, origin="edbs-meta") for key in sorted({safe_text(k, 40) for k in meta})
        )
        if options.get("isB2b") is True:
            refs.append(Ref("wb_b2b", "true", origin="edbs-meta"))
        if "requiredMeta" in row:
            fields.add("reference:edbs-meta")
        product_refs = [Ref("item_id", product), Ref("product_id", product)]
        if article:
            product_refs.append(Ref("offer_id", article))
        product_refs.extend(Ref("wb_barcode", code) for code in sorted({safe_text(c) for c in codes}))
        warehouse = str(order_id(row.get("warehouseId")))
        started = moment(row.get("createdAt"))
        if started is None:
            raise error()
        address = row.get("address") or {}
        if not isinstance(address, dict):
            raise error()
        delivery = delivery_slot(date)
        if address.get("fullAddress"):
            delivery["address"] = safe_text(address["fullAddress"], 2000)
        # One WB assembly assignment corresponds to one physical unit. The group is an alias.
        order_refs = [Ref("order_id", number, True)]
        if row.get("orderUid"):
            order_refs.append(Ref("wb_order_uid", safe_text(row["orderUid"])))
        if row.get("rid"):
            order_refs.append(Ref("wb_rid", safe_text(row["rid"])))
        line = LineSnapshot(
            number,
            tuple(product_refs),
            article or "WB " + product,
            1,
            None,
            None,
            (),
            ("cis",) if "sgtin" in meta else (),
            frozenset({"name", "article"}),
        )
        return ShipmentSnapshot(
            source=self.source,
            source_id=number,
            order_references=tuple(order_refs),
            references=tuple(refs),
            transition_failed=False,
            items=(line,),
            deadline=deadline(date),
            processing_started_at=started,
            warehouse_id=warehouse,
            warehouse_name="Склад WB " + warehouse,
            parent_reference=None,
            related_references=(),
            package_count_hint=1,
            fields_present=frozenset(fields),
            requirements_complete="requiredMeta" in row,
            observed_at=observed_at or datetime.now(UTC),
            delivery_details=delivery or None,
            **status,
        )

    def _dates(self, numbers):
        result = {}
        ids = list(map(order_id, numbers))
        for part in range(0, len(ids), 100):
            chunk = ids[part : part + 100]
            for row in self.http.rows(DATES, payload={"orders": chunk}):
                key = order_id(row.get("id"))
                if key not in chunk or key in result:
                    raise error()
                result[key] = row
        return result

    def _statuses(self, numbers):
        ids = list(map(order_id, numbers))
        for part in range(0, len(ids), 1000):
            for key, row in self.http.batch(STATUS, ids[part : part + 1000]).items():
                yield str(key), status_fields(row)

    def iter_shipments(self, since, until, *, cursor="", states=WORKING_STATES):
        rows = self.new_orders() if not cursor else {}
        if states is None or "awaiting_assembly" in states:
            numbers = tuple(rows)
            for start in range(0, len(numbers), 100):
                chunk = numbers[start : start + 100]
                dates = self._dates(chunk)
                snapshots = tuple(
                    self.shipment(
                        rows[n],
                        status_fields({"supplierStatus": "new", "wbStatus": "waiting", "errors": []}),
                        dates.get(int(n), {}),
                        observed_at=self.new_observed_at,
                    )
                    for n in chunk
                )
                yield ReadPage(self.source, "shipments", snapshots, None, False)
        if states is not None:
            yield ReadPage(self.source, "shipments", (), None, True)
            return
        while since <= until:
            end = since + min(until - since, timedelta(days=30) - timedelta(seconds=1))
            next_page, seen = int(cursor or 0), set()
            for _ in range(1000):
                if next_page in seen:
                    raise error("pagination")
                seen.add(next_page)
                page = self.http.request(
                    BASE,
                    params={
                        "dateFrom": int(since.timestamp()),
                        "dateTo": int(end.timestamp()),
                        "limit": 1000,
                        "next": next_page,
                    },
                )
                values, following = page.get("orders"), page.get("next")
                if not isinstance(values, list) or type(following) is not int or following < 0:
                    raise error("incomplete")
                if not values:
                    break
                if any(not isinstance(row, dict) for row in values):
                    raise error()
                saved = {
                    str(order_id(row.get("id"))): row for row in values if row.get("deliveryType") == "edbs"
                }
                snapshots = tuple(
                    self.shipment(saved[n], status) for n, status in self._statuses(saved) if status
                )
                if snapshots:
                    yield ReadPage(
                        self.source, "shipments", snapshots, str(following) if following else None, False
                    )
                if not following:
                    break
                next_page = following
            else:
                raise error("pagination")
            cursor = ""
            if end == until:
                break
            since = end + timedelta(seconds=1)
        yield ReadPage(self.source, "shipments", (), None, True)

    def get_shipments(self, numbers, *, dates=True):
        numbers = tuple(dict.fromkeys(str(order_id(n)) for n in numbers))
        if not numbers:
            return {}
        saved = self.resolver(self.source, numbers) if self.resolver else {}
        missing = set(numbers) - saved.keys()
        new = self.new_orders() if missing else {}
        sources = {n: new[n] for n in missing if n in new}
        identified = tuple(n for n in numbers if n in saved or n in sources)
        result = {}
        observed_at = datetime.now(UTC)
        statuses = dict(self._statuses(identified))
        dates = (
            self._dates(n for n in identified if statuses[n] and statuses[n]["state"] in WORKING_STATES)
            if dates
            else {}
        )
        for number, status in statuses.items():
            if not status:
                continue
            date = dates.get(int(number))
            if number in sources:
                result[number] = self.shipment(sources[number], status, date, observed_at=observed_at)
            else:
                stored = saved[number]
                result[number] = replace(
                    stored,
                    observed_at=observed_at,
                    deadline=deadline(date) if date else stored.deadline,
                    delivery_details=delivery_slot(date) or None,
                    **status,
                )
        return result

    def get_shipment(self, posting_number, *, dates=False):
        return self.get_shipments((posting_number,), dates=dates).get(str(order_id(posting_number)))

    def find_shipment_by_barcode(self, barcode):
        if (
            not barcode.startswith("WB-")
            or not barcode[3:].isascii()
            or not barcode[3:].isdigit()
            or len(barcode) > 22
        ):
            return None
        return self.get_shipment(barcode[3:])

    def delivery_contact(self, posting_number):
        key = order_id(posting_number)
        payload = self.http.request(CLIENT, payload={"orders": [key]})
        values = payload.get("orders")
        if values is None or values == []:
            return {}
        if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
            raise error()
        row = values[0]
        if order_id(row.get("orderID")) != key:
            raise error()
        info = {
            target: safe_text(row[field], maximum)
            for target, field, maximum in (("name", "firstName", 200), ("phone", "replacementPhone", 32))
            if row.get(field)
        }
        if not info.get("phone") and row.get("phone"):
            info["phone"] = safe_text(row["phone"], 32)
            if type(row.get("phoneCode")) is int and row["phoneCode"] > 0:
                info["extension"] = str(row["phoneCode"])
        return info
