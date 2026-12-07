"""Separate, explicitly limited client for Ozon exemplar operations.

Writes are single attempts. Their durable dispatch and reconciliation belong to
instance_data; the catalog/order read transport remains unable to invoke them.
"""

from decimal import Decimal

import httpx

from pack_v2.integrations.instances import InstanceSnapshot, OutcomeUnknown
from pack_v2.integrations.reading import ReadError

from .normalize import REQUIREMENTS
from .transport import OzonTransport, body_of

ROOT = "/fbs/posting/product/exemplar/"
GET = "/v6" + ROOT + "create-or-get"
VALIDATE = "/v5" + ROOT + "validate"
SET = "/v6" + ROOT + "set"
STATUS = "/v5" + ROOT + "status"
UPDATE = "/v1" + ROOT + "update"
POSTING = "/v3/posting/fbs/get"


def positive_id(value, *, field="product_id"):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ReadError(
            "invalid_response",
            reason="exemplar_id_missing" if field == "exemplar_id" and value is None else "field_format",
            field=field,
        )
    text = str(value)
    if not text.isascii() or not text.isdigit() or not 0 < int(text) < 2**63:
        raise ReadError("invalid_response", reason="field_format", field=field)
    return str(int(text))


def products_of(data):
    rows = data.get("products")
    if rows is None or rows == []:
        raise ReadError("incomplete", reason="products_missing", field="products")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 1000:
        raise ReadError("incomplete", reason="field_format", field="products")
    if any(not isinstance(p, dict) for p in rows):
        raise ReadError("invalid_response", reason="field_format", field="products")
    ids = [positive_id(p.get("product_id")) for p in rows]
    if len(set(ids)) != len(ids):
        raise ReadError("invalid_response", reason="duplicate_product", field="product_id")
    return rows


def requirement_ids(data, key, field):
    values = data.get(key, [])
    if not isinstance(values, list):
        raise ReadError("invalid_response", operation=POSTING, reason="field_format", field=field)
    try:
        return {positive_id(value, field=field) for value in values}
    except ReadError as error:
        raise error.at(POSTING) from None


class OzonInstanceAdapter:
    def __init__(self, source, credentials, *, transport=None):
        if source.marketplace != "ozon":
            raise ValueError("Wrong marketplace")
        self.source = source
        self.http = OzonTransport(credentials, transport=transport, attempts=1)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.http.close()

    def _call(self, path, payload, *, write=False):
        allowed = {SET, UPDATE} if write else {GET, VALIDATE, STATUS, POSTING}
        if path not in allowed:
            raise ValueError("Undeclared exemplar operation")
        try:
            return _plain(body_of(self.http._once(path, payload, allow_empty=write)))
        except httpx.TimeoutException:
            if write:
                raise OutcomeUnknown() from None
            raise ReadError("unavailable", operation=path, reason="timeout") from None
        except httpx.HTTPError:
            if write:
                raise OutcomeUnknown() from None
            raise ReadError("unavailable", operation=path, reason="connection") from None
        except ReadError as error:
            if write and (error.status is None or error.status >= 500):
                raise OutcomeUnknown() from None
            raise error.at(path) from None

    def discover(self, posting_number, *, posting_snapshot=None):
        try:
            return self._discover(posting_number, posting_snapshot=posting_snapshot)
        except ReadError as error:
            raise error.at(
                GET, reason="response_format" if error.kind == "invalid_response" else None
            ) from None

    def _discover(self, posting_number, *, posting_snapshot=None):
        data = self._call(GET, {"posting_number": posting_number})
        if data.get("posting_number") != posting_number:
            raise ReadError("invalid_response", reason="posting_mismatch", field="posting_number")
        products = products_of(data)
        boxes = data.get("multi_box_qty")
        if boxes is not None and (type(boxes) is not int or not 1 <= boxes <= 1000):
            raise ReadError("invalid_response", reason="field_format", field="multi_box_qty")
        # Only schema fields; no arbitrary raw response persistence.
        rows, seen = [], set()
        for product in products:
            quantity = product.get("quantity")
            exemplars = product.get("exemplars")
            if quantity is None:
                raise ReadError("incomplete", reason="quantity_missing", field="quantity")
            if type(quantity) is not int or not 1 <= quantity <= 1000:
                raise ReadError("incomplete", reason="field_format", field="quantity")
            if not isinstance(exemplars, list):
                raise ReadError("incomplete", reason="exemplars_missing", field="exemplars")
            if len(exemplars) != quantity:
                raise ReadError("incomplete", reason="exemplar_count", field="exemplars")
            row = {"product_id": positive_id(product["product_id"]), "quantity": quantity}
            for flag in (
                "is_mandatory_mark_needed",
                "is_mandatory_mark_possible",
                "is_gtd_needed",
                "is_rnpt_needed",
                "is_jw_uin_needed",
                "has_imei",
                "is_weight_needed",
            ):
                value = product.get(flag)
                if value is not None and type(value) is not bool:
                    raise ReadError("invalid_response", reason="field_format", field=flag)
                row[flag] = value
            for field in ("weight_min", "weight_max"):
                value = product.get(field)
                if value is not None:
                    if type(value) is not int or not 0 <= value < 10**9:
                        raise ReadError("invalid_response", reason="field_format", field=field)
                    row[field] = value
            if row.get("weight_max") and row.get("weight_min", 0) > row["weight_max"]:
                raise ReadError("invalid_response", reason="weight_range", field="weight_min")
            row["exemplars"] = []
            for raw in exemplars:
                if not isinstance(raw, dict):
                    raise ReadError("invalid_response", reason="field_format", field="exemplars")
                eid = positive_id(raw.get("exemplar_id"), field="exemplar_id")
                if eid in seen:
                    raise ReadError("invalid_response", reason="duplicate_exemplar", field="exemplar_id")
                seen.add(eid)
                unit = {"exemplar_id": eid}
                for key in ("gtd", "is_gtd_absent", "rnpt", "is_rnpt_absent", "weight", "marks"):
                    if key in raw and raw[key] is not None:
                        unit[key] = raw[key]
                marks = unit.setdefault("marks", [])
                if not isinstance(marks, list) or len(marks) > 10:
                    raise ReadError("invalid_response", reason="field_format", field="marks")
                clean = []
                for mark in marks:
                    if not isinstance(mark, dict):
                        raise ReadError("invalid_response", reason="field_format", field="marks")
                    if mark.get("mark_type") not in ("mandatory_mark", "imei", "jw_uin"):
                        raise ReadError("invalid_response", reason="unsupported_mark_type", field="mark_type")
                    if not isinstance(mark.get("mark"), str) or not 1 <= len(mark["mark"]) <= 512:
                        raise ReadError("invalid_response", reason="field_format", field="mark")
                    clean.append({"mark_type": mark["mark_type"], "mark": mark["mark"]})
                if sum(m["mark_type"] == "mandatory_mark" for m in clean) > 1:
                    raise ReadError("invalid_response", reason="multiple_marks", field="marks")
                unit["marks"] = clean
                for key in ("gtd", "rnpt"):
                    if key in unit and (
                        not isinstance(unit[key], str)
                        or len(unit[key]) > 128
                        or bool(unit[key])
                        and not unit[key].isprintable()
                    ):
                        raise ReadError("invalid_response", reason="field_format", field=key)
                    absent = "is_" + key + "_absent"
                    if absent in unit and type(unit[absent]) is not bool:
                        raise ReadError("invalid_response", reason="field_format", field=absent)
                if "weight" in unit:
                    weight = unit["weight"]
                    if (
                        isinstance(weight, bool)
                        or not isinstance(weight, (int, float))
                        or not 0 <= weight < 10**9
                    ):
                        raise ReadError("invalid_response", reason="field_format", field="weight")
                row["exemplars"].append(unit)
            row["exemplars"].sort(key=lambda e: int(e["exemplar_id"]))
            rows.append(row)
        if posting_snapshot is not None:
            return self._with_posting_snapshot(posting_number, rows, boxes, posting_snapshot)
        posting = self.posting(posting_number, full=False)
        required = posting.get("requirements")
        optional = posting.get("optional")
        required = {} if required is None else required
        optional = {} if optional is None else optional
        if not isinstance(required, dict) or not isinstance(optional, dict):
            raise ReadError(
                "invalid_response",
                operation=POSTING,
                reason="field_format",
                field="requirements" if not isinstance(required, dict) else "optional",
            )
        required_fields = {}
        for suffix, field in REQUIREMENTS.items():
            required_fields.setdefault(field, set()).update(
                requirement_ids(required, "products_requiring_" + suffix, "requirements")
            )
        optional_cis = requirement_ids(optional, "products_with_possible_mandatory_mark", "optional")
        for product in rows:
            key = product["product_id"]
            product["required_fields"] = [field for field, ids in required_fields.items() if key in ids]
            product["optional_fields"] = ["cis"] if key in optional_cis else []
        return InstanceSnapshot(
            self.source,
            posting_number,
            tuple(sorted(rows, key=lambda p: int(p["product_id"]))),
            boxes,
            posting,
        )

    def _with_posting_snapshot(self, posting_number, rows, boxes, snapshot):
        """Reuse the committed read from this opening, never a previous session's cache."""
        if snapshot.source != self.source or snapshot.source_id != posting_number:
            raise ReadError("invalid_response", reason="posting_mismatch", field="posting_number")
        items = {}
        for item in snapshot.items:
            keys = [r.value for r in item.product_references if r.kind == "sku"]
            if len(keys) != 1 or keys[0] in items:
                raise ReadError("invalid_response", reason="field_format", field="product_id")
            items[keys[0]] = item
        if {p["product_id"]: p["quantity"] for p in rows} != {
            key: item.quantity for key, item in items.items()
        }:
            raise ReadError("incomplete", reason="composition_mismatch", field="products")
        for product in rows:
            item = items[product["product_id"]]
            product["required_fields"] = list(item.required_fields)
            product["optional_fields"] = list(item.optional_fields)
        posting = {
            "posting_number": posting_number,
            "status": snapshot.source_status,
            "substatus": snapshot.source_substatus,
            "products": [{"sku": key, "quantity": item.quantity} for key, item in items.items()],
        }
        return InstanceSnapshot(
            self.source,
            posting_number,
            tuple(sorted(rows, key=lambda p: int(p["product_id"]))),
            boxes,
            posting,
        )

    def validate(self, payload):
        return self._call(VALIDATE, payload)

    def submit(self, payload):
        self._call(SET, payload, write=True)

    def status(self, posting_number):
        data = self._call(STATUS, {"posting_number": posting_number})
        if data.get("posting_number") != posting_number:
            raise ReadError(
                "invalid_response", operation=STATUS, reason="posting_mismatch", field="posting_number"
            )
        try:
            products_of(data)
        except ReadError as error:
            raise error.at(STATUS) from None
        return data

    def update(self, posting_number):
        self._call(UPDATE, {"posting_number": posting_number}, write=True)

    def posting(self, posting_number, *, full=True):
        raw = self._call(POSTING, {"posting_number": posting_number, "with": {"product_exemplars": full}})
        if raw.get("posting_number") != posting_number:
            raise ReadError(
                "invalid_response", operation=POSTING, reason="posting_mismatch", field="posting_number"
            )
        return {
            key: raw.get(key)
            for key in (
                "posting_number",
                "status",
                "substatus",
                "products",
                "product_exemplars",
                "requirements",
                "optional",
                "related_postings",
                "parent_posting_number",
            )
        }


def _plain(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value
