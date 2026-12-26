"""CommerceML catalog exchange. Never overwrite marketplace cards or existing product fields."""

from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from defusedxml.ElementTree import fromstring
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from .auto_match import request_matching
from .locking import lock
from .models import CommerceItem, CommerceSettings, Offer, OfferCode, Product, ProductCode, SupplyArchive


def number(raw):
    value = Decimal(raw.replace(",", ".").replace(" ", ""))
    if not value.is_finite() or not -8 <= value.as_tuple().exponent <= 15 or value.copy_abs() > 10**15:
        raise ValueError
    return format(value, "f")


def field(node, key):
    return (node.findtext(key) or "").strip()


def parse(data, config, *, exchange=None):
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
    groups = dict(config.get("groups", {}))
    stack = [(node, "") for node in root.findall(".//Классификатор/Группы/Группа")]
    while stack:
        node, parent = stack.pop()
        ident = field(node, "Ид")
        if not ident or len(ident) > 256:
            continue
        groups[ident] = [field(node, "Наименование") or ident, field(node, "ИдРодителя") or parent]
        stack.extend((child, ident) for child in node.findall("Группы/Группа"))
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
            if node.find("Группы") is not None:
                ids = [(n.text or "").strip() for n in node.findall("Группы/Ид")]
                for entry in node.findall("Группы/Группа"):
                    gid = field(entry, "Ид")
                    if not gid or len(gid) > 256:
                        continue
                    ids.append(gid)
                    # Inline labels fill gaps without flattening the classifier hierarchy.
                    if gid not in groups or groups[gid][0] == gid:
                        groups[gid] = [
                            field(entry, "Наименование") or gid,
                            field(entry, "ИдРодителя") or groups.get(gid, ("", ""))[1],
                        ]
                values["groups"] = list(dict.fromkeys(i for i in ids if i and len(i) <= 256))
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
    if exchange is not None:
        packages = root.findall(".//ПакетПредложений")
        if (
            len(packages) == 1
            and packages[0].find("Предложения") is not None
            and root.find(".//Каталог") is None
        ):
            exchange["offers_scope"] = field(packages[0], "ИдКаталога")
        exchange["has_products"] = root.find(".//Каталог/Товары/Товар") is not None
    # Only catalogue entries establish presence. Prices and stock can come in separate files.
    for catalog in root.iter("Каталог"):
        if catalog.find("Товары") is None:
            continue
        scope = field(catalog, "Ид")
        flag = (
            catalog.get("СодержитТолькоИзменения")
            or field(catalog, "СодержитТолькоИзменения")
            or root.get("СодержитТолькоИзменения", "")
        )
        snapshot = config.setdefault("catalog_batch", str(uuid4()))
        scopes = dict(config.get("catalog_scopes", {}))
        scopes[scope] = scopes.get(scope, True) and flag.strip().lower() in ("false", "0", "нет")
        config["catalog_scopes"] = scopes
        for node in catalog.findall("Товары/Товар"):
            values = changes[field(node, "Ид")]
            if scopes[scope]:
                values.setdefault("groups", [])
            values.update(catalog_scope=scope, catalog_batch=snapshot, catalog_deleted=values["deleted"])
    if groups:
        config["groups"] = groups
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
    for model, col in ((ProductCode, ProductCode.product_id), (OfferCode, OfferCode.offer_id)):
        for key, code in tx.execute(
            select(col, model.value).where(
                model.kind != "marketplace",
                ~func.upper(model.value).startswith("OZN"),
                ~func.upper(model.value).startswith("MRKT"),
            )
        ):
            if key in targets:
                codes[code].add(targets[key])
    return articles, codes


def other_sources(tx, source_id):
    articles = defaultdict(set)
    codes = defaultdict(set)
    for pid, oid, data in tx.execute(
        select(
            func.coalesce(CommerceItem.product_id, Offer.product_id),
            CommerceItem.offer_id,
            CommerceItem.payload,
        )
        .outerjoin(Offer, Offer.id == CommerceItem.offer_id)
        .outerjoin(Product, Product.id == func.coalesce(CommerceItem.product_id, Offer.product_id))
        .where(
            CommerceItem.source_id != source_id,
            Product.archived.is_not(True),
            Product.merged_into_id.is_(None),
            Offer.archived.is_not(True),
        )
    ):
        if not (pid or oid) or data.get("deleted"):
            continue
        target = (pid, None) if pid else (None, oid)
        if data.get("article"):
            articles[data["article"]].add(target)
        for code in data.get("codes", []):
            codes[code].add(target)
    return articles, codes


def import_xml(tx, data, config, *, exchange=None, source_id=1):
    changes = parse(data, config, exchange=exchange)
    lock(tx)
    ids = set(changes) | {k.split("#")[0] for k in changes}
    if len(ids) > 50000:
        raise ValueError
    rows = {
        row.external_id: row
        for row in tx.scalars(
            select(CommerceItem).where(CommerceItem.source_id == source_id, CommerceItem.external_id.in_(ids))
        )
    }
    if any(key not in rows or not (rows[key].product_id or rows[key].offer_id) for key in changes):
        articles, codes = match_index(tx)
        shared_articles, shared_codes = other_sources(tx, source_id)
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
            item = CommerceItem(source_id=source_id, external_id=ident, payload={})
            rows[ident] = item
            tx.add(item)
        if "catalog_deleted" in values:
            item.present = not values["catalog_deleted"]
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
        barcodes = payload.get("codes", [])
        article = payload.get("article")
        matches = set().union(*(shared_codes.get(c, set()) for c in barcodes)) | shared_articles.get(
            article, set()
        )
        if not matches:
            matches = set().union(*(codes.get(c, set()) for c in barcodes)) | articles.get(article, set())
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
    present = [key for key, v in changes.items() if v.get("catalog_deleted") is False]
    if present:
        tx.flush()
        targets = (
            select(func.coalesce(CommerceItem.product_id, Offer.product_id, CommerceItem.offer_id))
            .outerjoin(Offer, Offer.id == CommerceItem.offer_id)
            .where(CommerceItem.source_id == source_id, CommerceItem.external_id.in_(present))
        )
        tx.execute(delete(SupplyArchive).where(SupplyArchive.automatic, SupplyArchive.target.in_(targets)))
    config["last"] = datetime.now(UTC).isoformat()
    config["count"] = len(changes)
    request_matching(tx)


def display(value):
    return format(Decimal(value).normalize(), "f").replace(".", ",")


def source_names(tx):
    return {
        key: name or "1С"
        for key, name in tx.execute(
            select(CommerceSettings.id, CommerceSettings.config["title"].astext).order_by(CommerceSettings.id)
        )
    }


def group_tree(tx):
    names = source_names(tx)
    tree = {}
    for key, groups in tx.execute(select(CommerceSettings.id, CommerceSettings.config["groups"])):
        prefix = "" if key == 1 else f"{key}:"
        for gid, (label, parent) in (groups or {}).items():
            if len(names) > 1 and not parent:
                label = f"{names[key]} · {label}"
            tree[prefix + gid] = (label, prefix + parent if parent else "")
    return tree


def enrich(tx, items, actor, accounts, source_id=0):
    configs = {r.id: r.config for r in tx.scalars(select(CommerceSettings))}
    pids = [UUID(i["id"]) for i in items if i["id"]]
    ids = [UUID(c["id"]) for i in items for c in i["cards"]]
    stock = dict(
        tx.execute(select(Offer.id, Offer.balances).where(Offer.id.in_(ids), Offer.source_present)).all()
    )
    groups = defaultdict(list)
    for row in tx.scalars(
        select(CommerceItem).where(
            CommerceItem.present,
            CommerceItem.source_id == source_id if source_id else True,
            or_(CommerceItem.product_id.in_(pids), CommerceItem.offer_id.in_(ids)),
        )
    ):
        if not row.payload.get("deleted"):
            groups[str(row.product_id or row.offer_id)].append(row)
    for item in items:
        rows = groups[item["id"]] + [r for c in item["cards"] for r in groups[c["id"]]]
        lines = defaultdict(lambda: defaultdict(Decimal))
        lines["1С"]
        prices = set()
        item["source_balances"] = []
        item["source_prices"] = []
        grouped = defaultdict(list)
        for row in rows:
            grouped[row.source_id].append(row)
            item["codes"] = list(dict.fromkeys(item["codes"] + row.payload.get("codes", [])))
        for key, records in sorted(grouped.items()):
            config = configs.get(key, {})
            title = config.get("title", "1С")
            names = config.get("warehouses", {})
            types = config.get("types", {})
            selected = config.get("price") or (next(iter(types)) if len(types) == 1 else None)
            variants = {r.external_id.split("#")[0] for r in records if "#" in r.external_id}
            amounts = set()
            parts = defaultdict(Decimal)
            for row in records:
                if row.external_id in variants:
                    continue
                for wid, qty in row.payload.get("balances", {}).items():
                    parts[names.get(wid, wid or "Без разбивки")] += Decimal(qty)
                price = row.payload.get("prices", {}).get(selected)
                if price:
                    amount, currency = price
                    amounts.add(
                        display(amount)
                        + " "
                        + ("₽" if currency.upper() in ("RUB", "RUR", "РУБ", "643") else currency)
                    )
            prices.update(amounts)
            multi = len(configs) > 1
            for name, qty in parts.items():
                lines["1С"][(title + " · " if multi else "") + name] += qty
            if multi:
                item["source_balances"].append(
                    (
                        title,
                        display(sum(parts.values())) if parts else None,
                        [(name, display(qty)) for name, qty in sorted(parts.items())],
                    )
                )
                if len(amounts) == 1:
                    item["source_prices"].append((title, next(iter(amounts))))
        if len(prices) == 1:
            item["price"] = prices.pop()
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


def finish_catalog(tx, config, *, source_id=1):
    """Archive only after the last file, combining all parts and variants per local target."""
    batch = config.pop("catalog_batch", None)
    scopes = config.pop("catalog_scopes", {})
    if config.pop("catalog_failed", False) or not batch or not scopes:
        return
    lock(tx)
    request_matching(tx)
    payload = CommerceItem.payload
    rows = tx.execute(
        select(
            CommerceItem.external_id,
            func.coalesce(CommerceItem.product_id, Offer.product_id, CommerceItem.offer_id),
            payload["catalog_scope"].astext,
            payload["catalog_batch"].astext,
            payload["catalog_deleted"].astext,
        )
        .outerjoin(Offer, Offer.id == CommerceItem.offer_id)
        .where(CommerceItem.source_id == source_id)
    ).all()
    parents = {
        ext: (scope, seen, deleted)
        for ext, _, scope, seen, deleted in rows
        if "#" not in ext and scope is not None
    }
    missing = set()
    presence = {True: [], False: []}
    returned_variants = set()
    for ext, target, scope, seen, deleted in rows:
        if not target:
            continue
        if scope is None and "#" in ext:
            scope, seen, deleted = parents.get(ext.split("#", 1)[0], (scope, seen, deleted))
            if seen == batch and deleted == "false":
                returned_variants.add(target)
        # Before this upgrade a single 1C base had no per-item catalogue marker.
        if scope is None and len(scopes) == 1:
            scope = next(iter(scopes))
        if seen == batch and deleted == "true" or seen != batch and scopes.get(scope, False):
            missing.add(target)
            presence[False].append(ext)
        elif seen == batch:
            presence[True].append(ext)
    for state, keys in presence.items():
        for start in range(0, len(keys), 1000):
            tx.execute(
                update(CommerceItem)
                .where(
                    CommerceItem.source_id == source_id,
                    CommerceItem.external_id.in_(keys[start : start + 1000]),
                )
                .values(present=state)
            )
    keep = set(
        tx.scalars(
            select(func.coalesce(CommerceItem.product_id, Offer.product_id, CommerceItem.offer_id))
            .outerjoin(Offer, Offer.id == CommerceItem.offer_id)
            .where(CommerceItem.present, payload["deleted"].astext.is_distinct_from("true"))
        )
    )
    variants = list(returned_variants)
    for start in range(0, len(variants), 1000):
        tx.execute(
            delete(SupplyArchive).where(
                SupplyArchive.automatic, SupplyArchive.target.in_(variants[start : start + 1000])
            )
        )
    keys = list(missing - keep)
    for start in range(0, len(keys), 1000):
        tx.execute(
            insert(SupplyArchive)
            .values([dict(target=k, automatic=True) for k in keys[start : start + 1000]])
            .on_conflict_do_nothing()
        )
