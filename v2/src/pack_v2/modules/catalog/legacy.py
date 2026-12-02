"""Import warehouse identities without pretending that an Ozon SKU is a product_id."""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select

from pack_v2.modules.marking.public import Marking
from pack_v2.shared.errors import Conflict

from .models import LinkSkip, Offer, OfferCode, OfferRef, Product, ProductCode, ProductComponent


def import_catalog(tx, actor, accounts, products, links, sets, parts, skips):
    groups = {(r["account_id"], str(r["sku"])): r["group_id"] for r in links}
    main = {(r["account_id"], str(r["sku"])) for r in links if r["is_main"]}
    stock, offers, product_map = {}, {}, {}
    for row in products:
        key = row["account_id"], str(row["sku"])
        aid, market = accounts[key[0]]
        group = ("group", groups[key]) if key in groups else ("card", key)
        if group not in stock:
            stock[group] = Product(
                id=uuid4(),
                name=row.get("name") or "Товар " + key[1],
                article=row.get("offer_id"),
                use_source_name=True,
                use_source_article=True,
            )
            tx.add(stock[group])
            tx.flush()
        product = stock[group]
        offer = Offer(
            id=uuid4(),
            account_id=aid,
            product_id=product.id,
            name=row.get("name") or product.name,
            article=row.get("offer_id"),
            image_url=row.get("image"),
            archived=bool(row.get("archived")),
            marking_declared=None if row.get("marking_required") is None else bool(row["marking_required"]),
            source_present=True,
            observed_at=datetime.now(UTC),
        )
        tx.add(offer)
        tx.flush()
        refs = {("legacy_sku", key[1])}
        if market in ("yandex", "avito"):
            refs.add(("product_id", key[1]))
        if market in ("ozon", "avito"):
            refs.add(("sku", key[1]))
        if row.get("offer_id"):
            refs.add(("offer_id", row["offer_id"]))
        tx.add_all(OfferRef(account_id=aid, offer_id=offer.id, kind=k, value=v) for k, v in refs)
        for code in set(row.get("barcodes") or []):
            if not isinstance(code, str) or not 1 <= len(code) <= 512 or not code.isprintable():
                raise Conflict("В старом каталоге найден некорректный товарный штрихкод")
            kind = (
                "gtin"
                if Marking.gtins([code])
                else "marketplace"
                if code.startswith(("OZN", "MRKT"))
                else "other"
            )
            tx.add(OfferCode(offer_id=offer.id, kind=kind, value=code, origin=market))
        if key in main or key not in groups:
            if product.main_offer_id:
                raise Conflict("В группе сопоставления несколько основных карточек")
            product.main_offer_id = offer.id
            product.name, product.article = offer.name, offer.article
        offers[key], product_map[key] = offer.id, product
    for product in stock.values():
        if product.main_offer_id is None:
            raise Conflict("В старой группе сопоставления не выбрана основная карточка")
    tx.flush()
    configured = set()
    for recipe in sets:
        key = recipe["account_id"], str(recipe["sku"])
        product = product_map.get(key)
        if product is None or product.id in configured:
            raise Conflict("Не удалось однозначно сопоставить состав товара старой панели")
        configured.add(product.id)
        product.composition_kind = recipe["kind"]
        product.composition_active = bool(recipe["active"])
        selected = [p for p in parts if p["account_id"] == key[0] and str(p["set_sku"]) == key[1]]
        if product.composition_active and not selected:
            raise Conflict("В старом активном составе нет компонентов")
        totals = {}
        for part in selected:
            component = product_map.get((key[0], str(part["part_sku"]))) if part.get("part_sku") else None
            if component is None:
                code = part.get("barcode")
                if not code or not code.isprintable() or len(code) > 512:
                    raise Conflict("Компонент старого набора не сопоставлен и не имеет штрихкода")
                component = Product(id=uuid4(), name=part.get("title") or code)
                tx.add(component)
                tx.flush()
                tx.add(ProductCode(product_id=component.id, kind="own", value=code, origin="own"))
            if component.id == product.id or not 1 <= part["quantity"] <= 1000:
                raise Conflict("Некорректный состав товара в старой панели")
            totals[component.id] = totals.get(component.id, 0) + part["quantity"]
        for position, (component_id, count) in enumerate(totals.items()):
            tx.add(
                ProductComponent(
                    product_id=product.id,
                    part_key=str(uuid4()),
                    component_id=component_id,
                    quantity=count,
                    position=position,
                )
            )
    tx.flush()
    if tx.scalar(
        select(ProductComponent.product_id)
        .join(Product, Product.id == ProductComponent.component_id)
        .where(Product.composition_active.is_(True))
        .limit(1)
    ):
        raise Conflict("Вложенные составы нужно привести к плоскому списку перед переносом в v2")
    for row in skips:
        tx.add(LinkSkip(article=row["article"], actor_id=actor.id))
    return {k: str(v) for k, v in offers.items()}
