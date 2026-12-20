"""Read WB Content cards by nmID, including every size barcode."""

import json
from datetime import UTC, datetime

from pack_v2.integrations.product_images import allowed_url
from pack_v2.integrations.reading import Barcode, ExternalReference, OfferSnapshot, ReadError, ReadPage
from pack_v2.integrations.returns import moment

from .transport import CARDS, MARKET, error, order_id

PAGE_SIZE = 100


def cards_page(http, cursor, *, limit=PAGE_SIZE):
    try:
        data = http.request(
            CARDS,
            payload={
                "settings": {
                    "sort": {"ascending": True},
                    "cursor": {"limit": limit, **cursor},
                    "filter": {"withPhoto": -1},
                }
            },
        )
        rows, position = data.get("cards"), data.get("cursor")
        if (
            not isinstance(rows, list)
            or not isinstance(position, dict)
            or type(position.get("total")) is not int
            or position["total"] != len(rows)
            or len(rows) > limit
            or any(not isinstance(row, dict) for row in rows)
        ):
            raise error("incomplete")
        return rows, position
    except ReadError as failure:
        raise failure.at(CARDS) from None


def _position(data):
    updated = data.get("updatedAt")
    if not isinstance(updated, str) or len(updated) > 64 or moment(updated) is None:
        raise error("pagination")
    return {"updatedAt": updated, "nmID": order_id(data.get("nmID"))}


def _text(value, maximum):
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > maximum or not value.isprintable():
        raise error()
    return value.strip() or None


def _barcodes(card):
    sizes = card.get("sizes")
    if not isinstance(sizes, list):
        raise error("incomplete")
    codes = {}
    for size in sizes:
        if not isinstance(size, dict) or not isinstance(size.get("skus"), list):
            raise error("incomplete")
        for raw in size["skus"]:
            code = _text(raw, 512)
            if code:
                codes[code] = "marketplace"
    gtin = _text(card.get("gtin"), 512)
    if gtin:
        codes[gtin] = "gtin"
    return tuple(Barcode(code, kind, MARKET) for code, kind in sorted(codes.items()))


def _photo(card):
    photos = card.get("photos")
    if photos is None:
        return None
    if not isinstance(photos, list) or any(not isinstance(photo, dict) for photo in photos):
        raise error()
    for photo in photos:
        for key in ("c246x328", "c516x688", "big", "tm", "square"):
            url = photo.get(key)
            if allowed_url(url):
                return url
    return None


def _offer(source, card, observed_at):
    identifier = str(order_id(card.get("nmID")))
    name = _text(card.get("title"), 500)
    article = _text(card.get("vendorCode"), 256)
    fields = {"archived"}
    if "vendorCode" in card:
        fields.add("article")
    if name:
        fields.add("name")
    if "photos" in card:
        fields.add("image_url")
    if "needKiz" in card:
        if type(card["needKiz"]) is not bool:
            raise error()
        fields.add("marking_declared")
    if "sizes" in card:
        fields.add("barcodes")
    return OfferSnapshot(
        source,
        identifier,
        (ExternalReference("product_id", identifier, True),),
        name,
        article,
        _barcodes(card) if "sizes" in card else (),
        _photo(card),
        False,
        frozenset(fields),
        observed_at,
        marking_declared=card.get("needKiz"),
        size_ids=tuple(s["chrtID"] for s in card.get("sizes", []) if type(s.get("chrtID")) is int),
    )


def iter_catalog(http, source, *, cursor=""):
    try:
        position = _position(json.loads(cursor)) if cursor else {}
    except (ValueError, AttributeError, TypeError):
        raise error("pagination", operation=CARDS) from None
    seen_cursors, seen_cards = set(), set()
    for _ in range(1000):
        try:
            observed_at = datetime.now(UTC)
            rows, next_position = cards_page(http, position, limit=PAGE_SIZE)
            cards = tuple(_offer(source, row, observed_at) for row in rows)
            ids = {card.source_id for card in cards}
            if len(ids) != len(cards) or seen_cards.intersection(ids):
                raise error("pagination")
            seen_cards.update(ids)
            last = len(rows) < PAGE_SIZE
            token = None
            if not last:
                position = _position(next_position)
                token = json.dumps(position, separators=(",", ":"))
                if token in seen_cursors:
                    raise error("pagination")
                seen_cursors.add(token)
        except ReadError as failure:
            raise failure.at(CARDS) from None
        yield ReadPage(source, "catalog", cards, token, last)
        if last:
            return
    raise error("pagination", operation=CARDS)
