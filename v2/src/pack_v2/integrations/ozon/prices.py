"""Read-only Ozon product rates. Do not retain the raw response."""

from decimal import Decimal, InvalidOperation

from ..reading import ReadError
from .transport import body_of

PATH = "/v5/product/info/prices"


def number(value):
    if value is None or value == "":
        return None
    try:
        n = Decimal(str(value))
    except InvalidOperation:
        raise ReadError("invalid_response", operation=PATH) from None
    if not n.is_finite() or abs(n) > 10**16 or n.as_tuple().exponent < -12:
        raise ReadError("invalid_response", operation=PATH)
    return format(n, "f")


def fetch_prices(reader):
    cursor = ""
    seen = set()
    result = {}
    expected = None
    for _ in range(reader.max_pages):
        data = body_of(reader.http.read(PATH, dict(filter={"visibility": "ALL"}, limit=1000, cursor=cursor)))
        items = data.get("items")
        total = data.get("total_items", data.get("total"))
        if total is not None:
            if not str(total).isascii() or not str(total).isdigit() or len(str(total)) > 10:
                raise ReadError("invalid_response", operation=PATH)
            expected = int(total)
        if not isinstance(items, list) or len(items) > 1000:
            raise ReadError("invalid_response", operation=PATH)
        for row in items:
            if not isinstance(row, dict):
                raise ReadError("invalid_response", operation=PATH)
            pid = str(row.get("product_id"))
            article = row.get("offer_id")
            price = row.get("price")
            rates = row.get("commissions")
            if not (
                pid.isascii()
                and pid.isdigit()
                and len(pid) <= 32
                and isinstance(article, str)
                and len(article) <= 256
                and "\x00" not in article
                and isinstance(price, dict)
                and (rates is None or isinstance(rates, dict))
            ):
                raise ReadError("invalid_response", operation=PATH)
            if pid in result:
                raise ReadError("pagination", operation=PATH)
            currency = price.get("currency_code") or ""
            if not isinstance(currency, str) or len(currency) > 8 or "\x00" in currency:
                raise ReadError("invalid_response", operation=PATH)
            result[pid] = dict(
                article=article,
                values_json=dict(
                    currency=currency,
                    price=number(price.get("price")),
                    acquiring=number(row.get("acquiring")),
                    **{
                        field: number((rates or {}).get(field))
                        for field in (
                            "fbs_first_mile_min_amount",
                            "fbs_first_mile_max_amount",
                            "fbs_direct_flow_trans_min_amount",
                            "fbs_direct_flow_trans_max_amount",
                            "fbo_direct_flow_trans_min_amount",
                            "fbo_direct_flow_trans_max_amount",
                            "fbs_deliv_to_customer_amount",
                            "fbo_deliv_to_customer_amount",
                            "fbs_return_flow_amount",
                            "fbo_return_flow_amount",
                        )
                    },
                    **{
                        scheme: number((rates or {}).get("sales_percent_" + scheme))
                        for scheme in ("fbs", "fbo", "rfbs")
                    },
                ),
            )
        cursor = data.get("cursor")
        if not cursor or not items or len(result) == expected:
            if expected is not None and len(result) != expected:
                raise ReadError("incomplete", operation=PATH)
            return result
        if not isinstance(cursor, str) or len(cursor) > 4096 or cursor in seen:
            raise ReadError("pagination", operation=PATH)
        seen.add(cursor)
    raise ReadError("pagination", operation=PATH)


def add_customer_prices(reader, prices, catalog_skus):
    """Match by SKU, never by response order or by the seller's price."""
    skus = {pid: catalog_skus[pid] for pid in prices if pid in catalog_skus}
    missing = [pid for pid in prices if pid not in skus]
    for start in range(0, len(missing), reader.info_chunk_size):
        batch = missing[start : start + reader.info_chunk_size]
        path = "/v3/product/info/list"
        items = body_of(reader.http.read(path, {"product_id": batch})).get("items")
        if not isinstance(items, list):
            raise ReadError("invalid_response", operation=path)
        for item in items:
            if not isinstance(item, dict):
                continue
            pid, sku = str(item.get("id")), str(item.get("sku"))
            if pid in batch and sku.isascii() and sku.isdigit() and 0 < len(sku) <= 20 and int(sku):
                skus[pid] = sku

    by_sku = {}
    for pid, sku in skus.items():
        by_sku[sku] = pid if sku not in by_sku else None
    keys = [sku for sku, pid in by_sku.items() if pid]
    path = "/v1/product/prices/details"
    for start in range(0, len(keys), 1000):
        batch = keys[start : start + 1000]
        rows = body_of(reader.http.read(path, {"skus": batch})).get("prices")
        if not isinstance(rows, list) or len(rows) > 1000:
            raise ReadError("invalid_response", operation=path)
        pending = set(batch)
        for row in rows:
            if not isinstance(row, dict):
                continue
            sku = str(row.get("sku"))
            if sku not in pending:
                continue
            product = prices[by_sku[sku]]
            if row.get("offer_id") and row["offer_id"] != product["article"]:
                continue
            money = row.get("customer_price")
            if not isinstance(money, dict):
                continue
            currency = money.get("currency") or product["values_json"]["currency"]
            if not isinstance(currency, str) or not (
                currency.isascii() and currency.isalpha() and len(currency) == 3
            ):
                continue
            try:
                amount = number(money.get("amount"))
            except ReadError:
                continue
            if amount is not None and Decimal(amount) >= 0:
                pending.remove(sku)
                product["values_json"].update(customer_price=amount, customer_currency=currency.upper())


def select_categories(reader, prices):
    """Return category paths only for SKUs confirmed exclusive to Select."""
    path = "/v3/product/info/list"
    ids = list(prices)
    details = {}
    for start in range(0, len(ids), reader.info_chunk_size):
        batch = ids[start : start + reader.info_chunk_size]
        items = body_of(reader.http.read(path, {"product_id": batch})).get("items")
        if not isinstance(items, list):
            raise ReadError("invalid_response", operation=path)
        for item in items:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("id"))
            sku = str(item.get("sku"))
            if (
                pid not in batch
                or not sku.isascii()
                or not sku.isdigit()
                or not 0 < len(sku) <= 20
                or not int(sku)
            ):
                continue
            if sku in details:
                raise ReadError("invalid_response", operation=path)
            details[sku] = (pid, str(item.get("description_category_id")), str(item.get("type_id")))

    path = "/v1/product/visibility/info"
    resolved_skus = {pid: sku for sku, (pid, _, _) in details.items()}
    exclusive = {}
    keys = list(details)
    for start in range(0, len(keys), 350):
        batch = keys[start : start + 350]
        items = body_of(reader.http.read(path, {"skus": batch})).get("items")
        if not isinstance(items, list):
            raise ReadError("invalid_response", operation=path)
        for item in items:
            if not isinstance(item, dict):
                continue
            sku = str(item.get("sku"))
            if sku in batch and item.get("showcases_visibility") == "SELECT":
                pid, category, kind = details[sku]
                exclusive[pid] = (category, kind)
    if not exclusive:
        return {}, resolved_skus

    path = "/v1/description-category/tree"
    nodes = reader.http.read(path, {"language": "RU"}).get("result")
    if not isinstance(nodes, list) or not nodes:
        raise ReadError("invalid_response", operation=path)
    paths = {}
    stack = [(node, (), None) for node in nodes]
    while stack:
        node, names, category = stack.pop()
        if not isinstance(node, dict):
            continue
        if node.get("type_id") and node.get("type_name"):
            if len(names) >= 2:
                key = (category, str(node["type_id"]))
                value = (names[0], names[-1], node["type_name"])
                paths[key] = value if paths.get(key, value) == value else None
            continue
        if node.get("category_name"):
            names = (*names, node["category_name"])
        category = str(node.get("description_category_id") or category)
        children = node.get("children")
        if isinstance(children, list):
            stack.extend((child, names, category) for child in children)
    return {pid: paths.get(key) or () for pid, key in exclusive.items()}, resolved_skus
