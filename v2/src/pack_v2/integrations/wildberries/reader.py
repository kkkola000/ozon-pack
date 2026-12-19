"""Read eDBS assignments, retaining the saved composition once WB removes it from /new."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from pack_v2.integrations.reading import (
    WORKING_STATES,
    LineSnapshot,
    ReadError,
    ReadPage,
    ShipmentSnapshot,
)
from pack_v2.integrations.reading import (
    ExternalReference as Ref,
)
from pack_v2.integrations.returns import moment

from .catalog import iter_catalog
from .transport import (
    BASE,
    CLIENT,
    DATES,
    MARKET,
    NEW,
    STATUS,
    WAREHOUSES,
    WildberriesTransport,
    error,
    order_id,
)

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


def safe_text(value, maximum=256, *, field=None):
    if not isinstance(value, str) or not 1 <= len(value) <= maximum or not value.isprintable():
        raise error(reason="field_format", field=field)
    return value


def assignments(rows, operation, on_invalid):
    result = {}
    for row in rows:
        if str(row.get("deliveryType")).casefold() != "edbs":
            continue
        try:
            key = str(order_id(row.get("id"), operation=operation))
        except ReadError as failure:
            if on_invalid is None:
                raise
            on_invalid(failure)
            continue
        if key in result:
            raise error("pagination", operation=operation, field="id")
        result[key] = row
    return result


def delivery_slot(row):
    """An optional courier window must not prevent importing the assignment."""
    if not row:
        return {}
    try:
        day = date.fromisoformat(row["dDate"].split("T", 1)[0])
    except (AttributeError, KeyError, TypeError, ValueError):
        return {}
    result = {"date": day.isoformat()}
    for key, field in (("from", "dTimeFrom"), ("to", "dTimeTo")):
        value = row.get(field)
        if value in ("24:00", "24:00:00") and key == "to":
            result[key] = "24:00"
        elif value:
            try:
                parsed = time.fromisoformat(value)
            except (TypeError, ValueError):
                continue
            if parsed.tzinfo is None:
                result[key] = parsed.isoformat(timespec="seconds" if parsed.second else "minutes")
    return result


def deadline(slot):
    if not slot.get("to"):
        return None
    day = date.fromisoformat(slot["date"])
    if slot["to"] == "24:00":
        day, end = day + timedelta(days=1), time.min
    else:
        end = time.fromisoformat(slot["to"])
    return datetime.combine(day, end, ZoneInfo("Europe/Moscow")).astimezone(UTC)


def status_fields(row):
    errors = row.get("errors")
    if errors is None:
        errors = []
    if not isinstance(errors, list) or any(not isinstance(item, dict) for item in errors):
        raise error(reason="field_format", field="errors")
    if errors:
        if all(item.get("code") in (404, "404") for item in errors):
            return None
        raise error("invalid_request", field="errors")
    if "isError" in row and row["isError"] is not False:
        raise error("invalid_request", field="errors")
    seller = safe_text(row.get("supplierStatus"), 64, field="supplierStatus")
    wb = safe_text(row.get("wbStatus"), 64, field="wbStatus")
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

    def warehouses(self):
        rows = self.http.request(WAREHOUSES)
        if not isinstance(rows, list):
            raise error(operation=WAREHOUSES)
        result = {}
        for row in rows:
            if not isinstance(row, dict):
                raise error(operation=WAREHOUSES)
            wid = str(order_id(row.get("id"), operation=WAREHOUSES))
            result[wid] = (safe_text(row.get("name"), 500), [])
        return result

    def iter_catalog(self, *, cursor=""):
        return iter_catalog(self.http, self.source, cursor=cursor)

    def iter_returns(self, since, until):
        from .returns import iterate

        return iterate(self.http, self.source, since, until)

    def new_orders(self, on_invalid=None):
        if self.new is None:
            observed_at = datetime.now(UTC)
            orders = assignments(self.http.rows(NEW), NEW, on_invalid)
            self.new, self.new_observed_at = orders, observed_at
        return self.new

    def shipment(self, row, status, date=None, *, observed_at=None, operation=NEW):
        try:
            return self._shipment(row, status, date, observed_at)
        except ReadError as failure:
            raise failure.at(operation) from None

    def _shipment(self, row, status, date, observed_at):
        number = str(order_id(row.get("id")))
        article = safe_text(row["article"], field="article") if row.get("article") else None
        product = str(order_id(row.get("nmId", row.get("nmID")), field="nmId"))
        codes = row.get("skus")
        if codes is None:
            codes = []
        meta = row.get("requiredMeta")
        if meta is None:
            meta = []
        options = row.get("options") or {}
        if not isinstance(codes, list) or len(codes) > 1000:
            raise error(reason="field_format", field="skus")
        if not isinstance(meta, list) or len(meta) > 30:
            raise error(reason="field_format", field="requiredMeta")
        if not isinstance(options, dict):
            raise error(reason="field_format", field="options")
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
            Ref("wb_meta", key, origin="edbs-meta")
            for key in sorted({safe_text(k, 40, field="requiredMeta") for k in meta})
        )
        if options.get("isB2b") is True:
            refs.append(Ref("wb_b2b", "true", origin="edbs-meta"))
        if "requiredMeta" in row:
            fields.add("reference:edbs-meta")
        product_refs = [Ref("item_id", product), Ref("product_id", product)]
        if article:
            product_refs.append(Ref("offer_id", article))
        barcodes = {
            safe_text(str(c) if type(c) is int and c > 0 else c, 512, field="skus")
            for c in codes
            if c not in (None, "")
        }
        product_refs.extend(Ref("wb_barcode", code) for code in sorted(barcodes))
        warehouse_id = row.get("warehouseId", row.get("warehouseID"))
        warehouse = (
            None if warehouse_id in (None, 0, "0") else str(order_id(warehouse_id, field="warehouseId"))
        )
        started = moment(row.get("createdAt"))
        if started is None:
            raise error(reason="field_format", field="createdAt")
        address = row.get("address") or {}
        if not isinstance(address, dict):
            raise error(reason="field_format", field="address")
        delivery = delivery_slot(date)
        if isinstance(address.get("fullAddress"), str) and address["fullAddress"].strip():
            delivery["address"] = safe_text(" ".join(address["fullAddress"].split()), 2000, field="address")
        # One WB assembly assignment corresponds to one physical unit. The group is an alias.
        order_refs = [Ref("order_id", number, True)]
        if row.get("orderUid"):
            order_refs.append(Ref("wb_order_uid", safe_text(row["orderUid"], field="orderUid")))
        if row.get("rid"):
            order_refs.append(Ref("wb_rid", safe_text(row["rid"], field="rid")))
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
            deadline=deadline(delivery),
            processing_started_at=started,
            warehouse_id=warehouse,
            warehouse_name="Склад WB " + warehouse if warehouse else None,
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
                key = order_id(row.get("id", row.get("orderId")), operation=DATES)
                if key not in chunk or key in result:
                    raise error(operation=DATES, reason="posting_mismatch", field="id")
                result[key] = row
        return result

    def _statuses(self, numbers, on_invalid=None):
        ids = list(map(order_id, numbers))
        for part in range(0, len(ids), 1000):
            for key, row in self.http.batch(STATUS, ids[part : part + 1000]).items():
                try:
                    status = status_fields(row)
                except ReadError as failure:
                    if on_invalid is None:
                        raise failure.at(STATUS) from None
                    on_invalid(failure.at(STATUS))
                    continue
                yield str(key), status

    def iter_shipments(self, since, until, *, cursor="", states=WORKING_STATES):
        # Persist well-formed siblings. A partial read must still fail before reconciliation.
        first_failure = None

        def on_invalid(failure):
            nonlocal first_failure
            first_failure = first_failure or failure

        if states is None or "awaiting_assembly" in states:
            rows = self.new_orders(on_invalid) if not cursor else {}
            numbers = tuple(rows)
            for start in range(0, len(numbers), 100):
                chunk = numbers[start : start + 100]
                try:
                    dates = self._dates(chunk)
                except ReadError as failure:
                    if failure.kind not in ("invalid_response", "incomplete"):
                        raise
                    dates = {}
                    on_invalid(failure)
                status = status_fields({"supplierStatus": "new", "wbStatus": "waiting"})
                snapshots = []
                for n in chunk:
                    try:
                        snapshots.append(
                            self.shipment(
                                rows[n], status, dates.get(int(n)), observed_at=self.new_observed_at
                            )
                        )
                    except ReadError as failure:
                        on_invalid(failure)
                if snapshots:
                    yield ReadPage(self.source, "shipments", tuple(snapshots), None, False)
        if states is not None:
            if first_failure:
                raise first_failure
            yield ReadPage(self.source, "shipments", (), None, True)
            return
        while since <= until:
            end = since + min(until - since, timedelta(days=30) - timedelta(seconds=1))
            next_page, seen = int(cursor or 0), set()
            for _ in range(1000):
                if next_page in seen:
                    raise error("pagination", operation=BASE, field="next")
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
                if "orders" in page and values is None:
                    values = []
                if not isinstance(values, list):
                    raise error("incomplete", operation=BASE, field="orders")
                if (
                    isinstance(following, str)
                    and following.isascii()
                    and following.isdigit()
                    and len(following) <= 19
                ):
                    following = int(following)
                if type(following) is not int or following < 0:
                    raise error("incomplete", operation=BASE, field="next")
                if not values:
                    break
                if any(not isinstance(row, dict) for row in values):
                    raise error(operation=BASE, field="orders", reason="field_format")
                saved = assignments(values, BASE, on_invalid)
                snapshots = []
                for n, status in self._statuses(saved, on_invalid):
                    if status:
                        try:
                            snapshots.append(self.shipment(saved[n], status, operation=BASE))
                        except ReadError as failure:
                            on_invalid(failure)
                if snapshots:
                    yield ReadPage(
                        self.source,
                        "shipments",
                        tuple(snapshots),
                        str(following) if following else None,
                        False,
                    )
                if not following:
                    break
                next_page = following
            else:
                raise error("pagination", operation=BASE, field="next")
            cursor = ""
            if end == until:
                break
            since = end + timedelta(seconds=1)
        if first_failure:
            raise first_failure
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
                slot = delivery_slot(date)
                result[number] = replace(
                    stored,
                    observed_at=observed_at,
                    deadline=deadline(slot) if slot else stored.deadline,
                    delivery_details=slot or None,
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
