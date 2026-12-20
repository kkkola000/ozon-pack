"""CommerceML catalog exchange. Never overwrite marketplace cards or existing product fields."""

from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from defusedxml.ElementTree import fromstring
from sqlalchemy import or_, select

from .locking import lock
from .models import CommerceItem, CommerceSettings, Offer, OfferCode, Product, ProductCode


def number(raw):
    value = Decimal(raw.replace(",", ".").replace(" ", ""))
    if not value.is_finite() or not -8 <= value.as_tuple().exponent <= 15 or value.copy_abs() > 10**15:
        raise ValueError
    return format(value, "f")


def field(node, key):
    return (node.findtext(key) or "").strip()


def parse(data, config):
    root = fromstring(data, forbid_dtd=True)
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    if root.tag != "КоммерческаяИнформация":
        raise ValueError
    for tag, key in (("Склад", "warehouses"), ("ТипЦены", "types")):
        names = dict(config.get(key, {}))
        for node in root.iter(tag):
            ident = field(node, "Ид")
            name = field(node, "Наименование")
            if ident and name:
                names[ident] = name
        config[key] = names
    changes = {}
    for path in (".//Товары/Товар", ".//Предложения/Предложение"):
        for node in root.findall(path):
            ident = field(node, "Ид")
            if not ident or len(ident) > 256:
                raise ValueError
            values = changes.setdefault(ident, {})
            if node.get("Статус") == "Удален" or field(node, "ПометкаУдаления").lower() == "true":
                values.update(deleted=True, balances={}, prices={})
                continue
            values["deleted"] = False
            for key, tag in (("name", "Наименование"), ("article", "Артикул")):
                if field(node, tag):
                    values[key] = field(node, tag)
            codes = list(
                dict.fromkeys(n.text.strip() for n in node.iter("Штрихкод") if n.text and n.text.strip())
            )
            if codes:
                values["codes"] = codes
            prices = {}
            for price in node.findall("Цены/Цена"):
                price_id = field(price, "ИдТипаЦены")
                if price_id and field(price, "ЦенаЗаЕдиницу"):
                    prices[price_id] = [
                        number(field(price, "ЦенаЗаЕдиницу")),
                        field(price, "Валюта") or "RUB",
                    ]
                    config["types"].setdefault(price_id, price_id)
            if prices:
                values["prices"] = prices
            balances = {}
            for wh in (
                node.findall("Склад")
                + node.findall("Склады/Склад")
                + node.findall("Остатки/Остаток/Склад")
                + node.findall("Остатки/Остаток")
            ):
                wid = wh.get("ИдСклада") or field(wh, "ИдСклада") or field(wh, "Ид")
                qty = (
                    wh.get("КоличествоНаСкладе") or field(wh, "КоличествоНаСкладе") or field(wh, "Количество")
                )
                if wid and qty:
                    balances[wid] = number(qty)
            if balances:
                values.setdefault("balances", {}).update(balances)
            elif field(node, "Количество"):
                values["balances"] = {"": number(field(node, "Количество"))}
    if not changes and not any(
        root.find(".//" + tag) is not None for tag in ("Классификатор", "Каталог", "ПакетПредложений")
    ):
        raise ValueError
    return changes


def match_index(tx):
    articles = defaultdict(set)
    codes = defaultdict(set)
    targets = {}
    for pid, article in tx.execute(
        select(Product.id, Product.article).where(Product.merged_into_id.is_(None), ~Product.archived)
    ):
        targets[pid] = (pid, None)
        if article:
            articles[article].add(targets[pid])
    for oid, pid, article in tx.execute(
        select(Offer.id, Offer.product_id, Offer.article).where(
            Offer.source_present, Offer.archived.is_not(True)
        )
    ):
        targets[oid] = (pid, None) if pid else (None, oid)
        if article:
            articles[article].add(targets[oid])
    for col, value in ((ProductCode.product_id, ProductCode.value), (OfferCode.offer_id, OfferCode.value)):
        for key, code in tx.execute(select(col, value)):
            if key in targets:
                codes[code].add(targets[key])
    return articles, codes


def import_xml(tx, data, config):
    changes = parse(data, config)
    lock(tx)
    ids = set(changes) | {k.split("#")[0] for k in changes}
    if len(ids) > 50000:
        raise ValueError
    rows = {
        row.external_id: row
        for row in tx.scalars(select(CommerceItem).where(CommerceItem.external_id.in_(ids)))
    }
    articles, codes = (
        match_index(tx)
        if any(key not in rows or not (rows[key].product_id or rows[key].offer_id) for key in changes)
        else ({}, {})
    )
    created = []
    owned = {
        p.id: p
        for p in tx.scalars(
            select(Product).where(
                Product.id.in_([i.product_id for i in rows.values() if i.payload.get("created")]),
                Product.revision == 0,
                Product.merged_into_id.is_(None),
            )
        )
    }
    for ident in sorted(changes):
        values = changes[ident]
        item = rows.get(ident)
        if item is None:
            item = CommerceItem(external_id=ident, payload={})
            rows[ident] = item
            tx.add(item)
        old = item.payload
        if values.get("prices") and old.get("prices"):
            values["prices"] = {**old["prices"], **values["prices"]}
        item.payload = {**old, **values}
        if item.payload.get("created") and item.product_id in owned:
            product = owned[item.product_id]
            if values.get("name"):
                product.name = values["name"][:500]
            if values.get("article"):
                product.article = values["article"][:200]
        if item.product_id or item.offer_id or values["deleted"]:
            continue
        parent = rows.get(ident.split("#")[0]) if "#" in ident else None
        payload = {**(parent.payload if parent else {}), **item.payload}
        matches = set().union(*(codes.get(c, set()) for c in payload.get("codes", []))) or articles.get(
            payload.get("article"), set()
        )
        if len(matches) == 1:
            item.product_id, item.offer_id = next(iter(matches))
        elif parent and not item.payload.get("codes") and (parent.product_id or parent.offer_id):
            item.product_id, item.offer_id = parent.product_id, parent.offer_id
        elif payload.get("name"):
            pid = uuid4()
            created.append(
                Product(
                    id=pid, name=payload["name"][:500], article=(payload.get("article") or "")[:200] or None
                )
            )
            item.product_id = pid
            item.payload = {**item.payload, "created": True}
    # Imported codes are display/search metadata only. Do not extend the scanner's accepted codes.
    if created:
        tx.add_all(created)
        tx.flush(created)
    config["last"] = datetime.now(UTC).isoformat()
    config["count"] = len(changes)


def display(value):
    return format(Decimal(value).normalize(), "f").replace(".", ",")


def enrich(tx, items, actor, accounts):
    cfg = tx.get(CommerceSettings, 1)
    config = cfg.config if cfg else {}
    pids = [UUID(i["id"]) for i in items if i["id"]]
    ids = [UUID(c["id"]) for i in items for c in i["cards"]]
    stock = dict(
        tx.execute(select(Offer.id, Offer.balances).where(Offer.id.in_(ids), Offer.source_present)).all()
    )
    groups = defaultdict(list)
    for row in tx.scalars(
        select(CommerceItem).where(or_(CommerceItem.product_id.in_(pids), CommerceItem.offer_id.in_(ids)))
    ):
        if not row.payload.get("deleted"):
            groups[str(row.product_id or row.offer_id)].append(row)
    names = config.get("warehouses", {})
    types = config.get("types", {})
    selected = config.get("price") or (next(iter(types)) if len(types) == 1 else None)
    for item in items:
        rows = groups[item["id"]] + [r for c in item["cards"] for r in groups[c["id"]]]
        variants = {r.external_id.split("#")[0] for r in rows if "#" in r.external_id}
        values = [r.payload for r in rows if r.external_id not in variants]
        for row in rows:
            if row.external_id in variants:
                item["codes"] = list(dict.fromkeys(item["codes"] + row.payload.get("codes", [])))
        lines = defaultdict(lambda: defaultdict(Decimal))
        lines["1С"]
        prices = set()
        for payload in values:
            for wid, qty in payload.get("balances", {}).items():
                lines["1С"][names.get(wid, wid or "Без разбивки")] += Decimal(qty)
            price = payload.get("prices", {}).get(selected)
            if price:
                prices.add(tuple(price))
            item["codes"] = list(dict.fromkeys(item["codes"] + payload.get("codes", [])))
        if len(prices) == 1:
            amount, currency = prices.pop()
            item["price"] = (
                display(amount)
                + " "
                + ("₽" if currency.upper() in ("RUB", "RUR", "РУБ", "643") else currency)
            )
        for card in item["cards"]:
            aid = UUID(card["account_id"])
            if accounts and aid not in accounts:
                continue
            market = card["marketplace"]
            target = lines[
                {"ozon": "Ozon", "yandex": "Яндекс", "wildberries": "WB", "avito": "Авито"}.get(
                    market, market
                )
            ]
            for wid, (name, qty) in (stock.get(UUID(card["id"])) or {}).items():
                if actor.warehouse_ids is not None and f"{aid}:id:{wid}" not in actor.warehouse_ids:
                    continue
                target[card["account_title"] + " · " + name] += Decimal(str(qty))
        item["balances"] = [
            (
                label,
                display(sum(parts.values())) if parts else None,
                [(n, display(q)) for n, q in sorted(parts.items())],
            )
            for label, parts in lines.items()
        ]
