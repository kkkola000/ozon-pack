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
