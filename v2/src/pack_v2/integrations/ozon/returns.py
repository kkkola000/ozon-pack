from datetime import UTC, datetime

from pack_v2.integrations.reading import ReadError, ReadPage
from pack_v2.integrations.returns import ReturnSnapshot, moment, quantity, text

from .transport import body_of


def normalize(
    source, raw, *, pickup_statuses=("ArrivedAtReturnPlace",), received_statuses=("ReceivedBySeller",)
):
    try:
        number = text(raw["id"])
        if not number:
            raise ValueError()
        product = raw.get("product") or {}
        visual = raw.get("visual") or {}
        status = visual.get("status") or {}
        logistic = raw.get("logistic") or {}
        storage = raw.get("storage") or {}
        code = text(status.get("sys_name")) or "unknown"
        state = (
            "pickup" if code in pickup_statuses else "received" if code in received_statuses else "transit"
        )
        sku, offer = text(product.get("sku")), text(product.get("offer_id"))
        refs = [[kind, value] for kind, value in (("sku", sku), ("offer_id", offer)) if value]
        lines = (
            {
                "id": sku or offer or number,
                "name": text(product.get("name"), 500) or "Товар возврата",
                "article": offer,
                "quantity": quantity(product.get("quantity", 1)),
                "references": refs,
            },
        )
        return ReturnSnapshot(
            source,
            number,
            text(raw.get("posting_number")),
            text(raw.get("order_number")),
            text(raw.get("order_id")),
            None,
            code,
            text(status.get("display_name"), 200) or code,
            state,
            lines,
            tuple(v for v in [text(logistic.get("barcode")), text(raw.get("posting_number"))] if v),
            text((raw.get("place") or {}).get("name"), 500),
            text(raw.get("return_reason_name"), 500),
            moment(storage.get("utilization_forecast_date"), end_of_day=True),
            (moment(logistic.get("final_moment")) or moment(visual.get("change_moment")))
            if state == "received"
            else None,
            datetime.now(UTC),
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ReadError("invalid_response") from None


def iterate(
    client,
    since,
    until,
    *,
    pickup_statuses=("ArrivedAtReturnPlace",),
    received_statuses=("ReceivedBySeller",),
):
    # One documented filter field per request: all pickups and recent status changes.
    filters = [
        *({"visual_status_name": value} for value in pickup_statuses),
        {
            "visual_status_change_moment": {
                "time_from": since.astimezone(UTC).isoformat(),
                "time_to": until.astimezone(UTC).isoformat(),
            }
        },
    ]
    for selected in filters:
        seen, last = set(), 0
        for _ in range(1000):
            data = body_of(
                client.http.read("/v1/returns/list", {"limit": 500, "last_id": last, "filter": selected})
            )
            values, more = data.get("returns"), data.get("has_next")
            if not isinstance(values, list) or type(more) is not bool:
                raise ReadError("invalid_response")
            snapshots = tuple(
                normalize(
                    client.source, value, pickup_statuses=pickup_statuses, received_statuses=received_statuses
                )
                for value in values
            )
            keys = [s.source_id for s in snapshots]
            if any(key in seen for key in keys) or len(set(keys)) != len(keys) or more and not keys:
                raise ReadError("pagination")
            seen.update(keys)
            yield ReadPage(client.source, "returns", snapshots, keys[-1] if more else None, not more)
            if not more:
                break
            try:
                following = int(keys[-1])
                if following <= last:
                    raise ValueError()
            except ValueError:
                raise ReadError("pagination") from None
            last = following
        else:
            raise ReadError("incomplete")
