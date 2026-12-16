from datetime import UTC, datetime

from pack_v2.integrations.reading import ReadPage
from pack_v2.integrations.returns import ReturnSnapshot, moment, quantity, text

from .transport import body, error, positive


def normalize(source, campaign, raw):
    try:
        number, order = positive(raw["id"]), positive(raw["orderId"])
        status = text(raw.get("shipmentStatus")) or "UNKNOWN"
        state = "pickup" if status == "READY_FOR_PICKUP" else "received" if status == "PICKED" else "transit"
        lines, barcodes = [], []
        for index, item in enumerate(raw["items"]):
            offer = text(item["shopSku"])
            if not offer:
                raise ValueError()
            lines.append(
                {
                    "id": str(index),
                    "name": offer,
                    "article": offer,
                    "quantity": quantity(item["count"]),
                    "references": [["offer_id", offer]],
                }
            )
            for track in item.get("tracks") or []:
                value = text(track.get("trackCode"))
                if value:
                    barcodes.append(value)
        if not lines:
            raise ValueError()
        return ReturnSnapshot(
            source,
            f"{campaign}:{number}",
            order,
            None,
            order,
            campaign,
            status,
            {"READY_FOR_PICKUP": "Готов к выдаче", "PICKED": "Получен продавцом"}.get(status, status),
            state,
            tuple(lines),
            tuple(dict.fromkeys([order, *barcodes])),
            text((raw.get("logisticPickupPoint") or {}).get("name"), 500),
            text(raw.get("returnType")),
            moment(raw.get("pickupTillDate"), end_of_day=True),
            moment(raw.get("updateDate")) if state == "received" else None,
            datetime.now(UTC),
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        raise error("invalid_response") from None


def campaigns(client):
    found, seen = [], set()
    for page in range(1, 1001):
        data = client.http.read("GET", "/v2/campaigns", params={"page": page, "pageSize": 100})
        values = data.get("campaigns")
        if not isinstance(values, list):
            raise error("invalid_response")
        for item in values:
            campaign = positive(item.get("id"))
            business = positive((item.get("business") or {}).get("id"))
            if campaign in seen:
                raise error("pagination")
            seen.add(campaign)
            if business == client.http.business:
                found.append(campaign)
        pager = data.get("pager") or {}
        total = pager.get("pagesCount", 1)
        if type(total) is not int or not 1 <= total <= 1000:
            raise error("pagination")
        if page >= total:
            return found
    raise error("incomplete")


def iterate(client, since, until, *, stream="all"):
    for campaign in campaigns(client):
        filters = []
        if stream != "received":
            filters.append({"shipmentStatuses": "READY_FOR_PICKUP"})
        if stream != "pickup":
            dates = {"fromDate": since.date().isoformat(), "toDate": until.date().isoformat()}
            if stream == "received":
                dates["shipmentStatuses"] = "PICKED"
            filters.append(dates)
        for params in filters:
            seen, token, ids = set(), None, set()
            for _ in range(1000):
                query = dict(params, limit=100)
                if token:
                    query["pageToken"] = token
                data = body(client.http.read("GET", f"/v2/campaigns/{campaign}/returns", params=query))
                values = data.get("returns")
                if not isinstance(values, list):
                    raise error("incomplete")
                snapshots = tuple(normalize(client.source, campaign, value) for value in values)
                keys = [s.source_id for s in snapshots]
                if len(keys) != len(set(keys)) or any(key in ids for key in keys):
                    raise error("pagination")
                ids.update(keys)
                next_token = (data.get("paging") or {}).get("nextPageToken") or None
                if next_token:
                    text(next_token, 4096)
                    if next_token in seen:
                        raise error("pagination")
                    seen.add(next_token)
                yield ReadPage(client.source, "returns", snapshots, next_token, not bool(next_token))
                if not next_token:
                    break
                token = next_token
            else:
                raise error("incomplete")
