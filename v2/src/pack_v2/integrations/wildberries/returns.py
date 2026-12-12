"""Physical seller returns from WB Analytics. A claim or cancellation is not a receipt."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from pack_v2.integrations.reading import ReadError, ReadPage
from pack_v2.integrations.returns import ReturnSnapshot, text

from .transport import RETURNS, error, order_id

MSK = ZoneInfo("Europe/Moscow")
PAGE_SIZE = 1000


def _time(row, field):
    raw = row.get(field)
    if raw is None or raw == "":
        return None
    try:
        value = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        raise error(reason="field_format", field=field) from None
    # The seller report also supplies local timestamps without an offset.
    return (value if value.tzinfo else value.replace(tzinfo=MSK)).astimezone(UTC)


def _identifier(value):
    if value in (None, "", 0, "0"):
        return None
    if type(value) not in (int, str):
        raise ValueError
    return text(value)


def _description(value, limit=500):
    if value is not None and not isinstance(value, str):
        raise ValueError
    return text(" ".join((value or "").split()), limit)


def normalize(source, row, observed_at):
    srid = _identifier(row.get("srid"))
    shk = _identifier(row.get("shkId"))
    sticker = _identifier(row.get("stickerId"))
    number = _identifier(row.get("orderId"))
    if number:
        number = str(order_id(number, field="orderId"))
    identifier = srid or (f"shk:{shk}" if shk else f"sticker:{sticker}" if sticker else None)
    if not identifier or len(identifier) > 256:
        raise error(reason="field_format", field="srid")
    status = _description(row.get("returnStatus"), 100)
    if not status:
        raise error(reason="field_format", field="returnStatus")
    label = status.strip().casefold()
    ready = _time(row, "readyToReturnDt")
    received = _time(row, "completedDt")
    expires = _time(row, "expiredDt")
    if received and received <= observed_at:
        state = "received"
    elif received or label in {"выдан", "выдан продавцу", "получен продавцом"}:
        # No confirmed time of receipt. Keep it out of automatic daily acts.
        state, received = "unknown", None
    elif expires and expires <= observed_at:
        state = "closed"
    elif label in {"отменён", "отменен", "утилизирован", "срок хранения истёк", "срок хранения истек"}:
        state = "closed"
    elif (ready and ready <= observed_at) or (not ready and label in {"готов к выдаче", "готов к получению"}):
        state = "pickup"
    else:
        state = "transit"

    product = _identifier(row.get("nmId"))
    sku = _identifier(row.get("sku"))
    refs = []
    if product:
        refs.append(["product_id", product])
    if sku:
        refs.append(["wb_barcode", sku])
    item = {
        "id": "1",  # Each report row describes one physical unit.
        "name": _description(row.get("subjectName")) or "Товар Wildberries",
        "article": product,
        "quantity": 1,
        "references": refs,
    }
    codes = (sticker, shk, srid, number, "WB-" + number if number else None)
    return ReturnSnapshot(
        source=source,
        source_id=identifier,
        posting_number=number,
        order_number=srid,
        external_order_id=number,
        campaign_id=None,
        source_status=status,
        status_label=status,
        state=state,
        items=(item,),
        barcodes=tuple(dict.fromkeys(code for code in codes if code)),
        place=_description(row.get("dstOfficeAddress")),
        reason=_description(row.get("returnReason") or row.get("returnType")),
        pickup_until=expires,
        received_at=received,
        observed_at=observed_at,
    )


def iterate(http, source, since, until):
    # WB filters on the return order date. Include earlier orders issued to the seller
    # on the selected day. A single day with equal dateFrom/dateTo is rejected by WB.
    end = until.astimezone(MSK).date()
    start = since.astimezone(MSK).date()
    selected_day = start == end
    params = {
        "dateFrom": (end - timedelta(days=30) if selected_day else start).isoformat(),
        "dateTo": end.isoformat(),
        "limit": PAGE_SIZE,
    }
    seen, offset, total = set(), 0, None
    observed_at = datetime.now(UTC)
    for _ in range(1000):
        data = http.request(RETURNS, params={**params, "offset": offset})
        count, rows = data.get("count"), data.get("report")
        if type(count) is not int or count < 0 or total is not None and total != count:
            raise error("incomplete", operation=RETURNS, field="count")
        total = count
        if total == 0 and "report" in data and rows is None:
            rows = []
        if (
            not isinstance(rows, list)
            or len(rows) > PAGE_SIZE
            or offset + len(rows) > total
            or not rows
            and offset < total
            or any(not isinstance(row, dict) for row in rows)
        ):
            raise error("incomplete", operation=RETURNS, field="report")
        try:
            snapshots = []
            for row in rows:
                snapshot = normalize(source, row, observed_at)
                if snapshot.source_id in seen:
                    raise error("pagination", field="srid")
                seen.add(snapshot.source_id)
                if (
                    selected_day
                    and snapshot.received_at
                    and snapshot.received_at.astimezone(MSK).date() != end
                ):
                    continue
                snapshots.append(snapshot)
        except ReadError as failure:
            raise failure.at(RETURNS) from None
        except (TypeError, ValueError, OverflowError):
            raise error(operation=RETURNS, field="report", reason="field_format") from None
        offset += len(rows)
        last = offset == total
        yield ReadPage(source, "returns", tuple(snapshots), None if last else str(offset), last)
        if last:
            return
    raise error("pagination", operation=RETURNS)
