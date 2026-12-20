"""Read-only seller warehouse quantities for the catalog. Missing values are unknown."""

import logging
from dataclasses import replace

from .reading import ReadError


def quantity(value):
    if type(value) is not int or not -(2**53) < value < 2**53:
        raise ValueError
    return value


def ozon(reader, items):
    articles = {i.article: i.source_id for i in items if i.article}
    if not articles:
        return {}
    payload = {"offer_id": list(articles), "limit": 1000}
    result = {}
    seen = set()
    for _ in range(100):
        response = reader.http.read("/v2/product/info/stocks-by-warehouse/fbs", payload)
        for row in response["products"]:
            key = articles.get(row.get("offer_id"))
            if not key:
                continue
            wid = str(row["warehouse_id"])
            result.setdefault(key, {})[wid] = [
                str(row.get("warehouse_name") or wid),
                quantity(row["free_stock"]),
            ]
        if not response.get("has_next"):
            return result
        cursor = response["cursor"]
        if not cursor or cursor in seen:
            break
        seen.add(cursor)
        payload["cursor"] = cursor
    raise ValueError


def yandex(reader, items, warehouses):
    result = {}
    ids = [i.source_id for i in items]
    for campaign in sorted({str(c) for _, campaigns in warehouses.values() for c in campaigns}):
        if not campaign.isdecimal():
            raise ValueError
        for data, _ in reader.pages(f"/v2/campaigns/{campaign}/offers/stocks", {"offerIds": ids}, limit=100):
            for warehouse in data["warehouses"]:
                wid = str(warehouse["warehouseId"])
                name = warehouses.get(wid, (wid, []))[0]
                for row in warehouse["offers"]:
                    for stock in row["stocks"]:
                        if stock["type"] == "FIT":
                            result.setdefault(row["offerId"], {})[wid] = [name, quantity(stock["count"])]
    return result


def wb(reader, items, warehouses):
    sizes = {size: item.source_id for item in items for size in item.size_ids}
    ids = list(sizes)
    result = {}
    for wid, (name, _) in warehouses.items():
        if not wid.isdecimal():
            raise ValueError
        for start in range(0, len(ids), 1000):
            response = reader.http.request(
                f"/api/v3/stocks/{wid}", payload={"chrtIds": ids[start : start + 1000]}
            )
            for row in response["stocks"]:
                item = sizes[int(row["chrtId"])]
                value = result.setdefault(item, {}).setdefault(wid, [name, 0])
                value[1] += quantity(row["amount"])
    return result


def avito(reader, items):
    data = reader.http.stocks([int(i.source_id) for i in items])
    return {str(r["itemId"]): {"total": ["Без разбивки", quantity(r["quantity"])]} for r in data["stocks"]}


class CatalogBalances:
    def __init__(self):
        self.warehouses = None
        self.failed = False

    def read(self, reader, page):
        items = [i for i in page.items if not i.archived]
        if not items or self.failed:
            return page
        market = page.source.marketplace
        try:
            if market in ("wildberries", "yandex"):
                if self.warehouses is None:
                    self.warehouses = reader.warehouses()
                values = (wb if market == "wildberries" else yandex)(reader, items, self.warehouses)
            elif market == "ozon":
                values = ozon(reader, items)
            elif market == "avito":
                values = avito(reader, items)
            else:
                return page
        except (ReadError, KeyError, ValueError, TypeError, AttributeError) as exc:
            # Do not repeatedly call a denied or throttled endpoint, or abort card import.
            self.failed = True
            logging.getLogger(__name__).warning(
                "Catalog balances unavailable for %s (%s)", market, type(exc).__name__
            )
            return page
        return replace(page, items=tuple(replace(i, balances=values.get(i.source_id)) for i in page.items))
