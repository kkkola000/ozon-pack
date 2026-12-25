"""Warehouse read models; marketplace snapshots are never edited here."""

import hashlib
from uuid import UUID

from sqlalchemy import Boolean, String, and_, exists, func, literal, or_, select
from sqlalchemy.dialects.postgresql import aggregate_order_by

from pack_v2.integrations.public import Connections
from pack_v2.shared.errors import NotFound

from .models import CommerceItem, LinkSkip, Offer, OfferCode, OfferRef, Product, ProductCode, ProductComponent


def rows(tx, products=(), offers=(), *, include_products=True):
    products = list(products)
    ids = {p.id for p in products}
    found = list(
        tx.scalars(select(Offer).where(Offer.product_id.in_(ids)).order_by(Offer.created_at, Offer.id))
    )
    known = {o.id for o in found}
    for offer in offers:
        if offer.id not in known:
            found.append(offer)
            known.add(offer.id)
    account_ids = {o.account_id for o in found}
    accounts = {account_id: Connections.account_label(tx, account_id) for account_id in account_ids}
    codes, refs, own, components = {}, {}, {}, {}
    for r in tx.scalars(
        select(OfferCode).where(OfferCode.offer_id.in_([o.id for o in found])).order_by(OfferCode.value)
    ):
        codes.setdefault(r.offer_id, []).append(r.value)
    for r in tx.scalars(
        select(OfferRef)
        .where(OfferRef.offer_id.in_([o.id for o in found]))
        .order_by(OfferRef.kind, OfferRef.value)
    ):
        refs.setdefault(r.offer_id, []).append((r.kind, r.value))
    for r in tx.scalars(
        select(ProductCode).where(ProductCode.product_id.in_(ids)).order_by(ProductCode.value)
    ):
        own.setdefault(r.product_id, []).append(r.value)
    for r in tx.scalars(
        select(ProductComponent)
        .where(ProductComponent.product_id.in_(ids))
        .order_by(ProductComponent.position, ProductComponent.part_key)
    ):
        components.setdefault(r.product_id, []).append(r)
    product_map = {p.id: p for p in products}
    cards = {}
    for o in found:
        a = accounts[o.account_id]
        p = product_map.get(o.product_id)
        cards[o.id] = {
            "id": str(o.id),
            "account_id": str(o.account_id),
            "account_title": a.title,
            "marketplace": a.marketplace,
            "name": o.name,
            "article": o.article,
            "image_url": o.image_url,
            "codes": list(dict.fromkeys(codes.get(o.id, []))),
            "references": refs.get(o.id, []),
            "archived": o.archived,
            "source_present": o.source_present,
            "marking_declared": o.marking_declared,
            "revision": o.revision,
            "product_id": str(o.product_id) if o.product_id else None,
            "product_revision": p.revision if p else None,
            "product_composition_kind": p.composition_kind if p else "ordinary",
        }
    if not include_products:
        return [], cards
    result = []
    for p in products:
        members = [c for c in cards.values() if c["product_id"] == str(p.id)]
        main = next((c for c in members if c["id"] == str(p.main_offer_id)), None)
        image = next((c["image_url"] for c in ([main] if main else []) + members if c.get("image_url")), None)
        name = main["name"] if main and p.use_source_name else p.name
        article = main["article"] if main and p.use_source_article else p.article
        result.append(
            {
                "id": str(p.id),
                "name": name,
                "article": article,
                "image_url": image,
                "local_name": p.name,
                "local_article": p.article,
                "use_source_name": p.use_source_name,
                "use_source_article": p.use_source_article,
                "archived": p.archived,
                "revision": p.revision,
                "main_offer_id": str(p.main_offer_id) if p.main_offer_id else None,
                "cards": members,
                "own_codes": own.get(p.id, []),
                "codes": list(dict.fromkeys(own.get(p.id, []) + [v for c in members for v in c["codes"]])),
                "composition_kind": p.composition_kind,
                "composition_active": p.composition_active,
                "component_count": len(components.get(p.id, [])),
            }
        )
    return result, cards


def detail(tx, product_id):
    p = tx.get(Product, product_id)
    if not p or p.merged_into_id:
        raise NotFound("Товар не найден или объединён с другим товаром")
    result = rows(tx, [p])[0][0]
    parts = list(
        tx.scalars(
            select(ProductComponent)
            .where(ProductComponent.product_id == p.id)
            .order_by(ProductComponent.position, ProductComponent.part_key)
        )
    )
    components = list(tx.scalars(select(Product).where(Product.id.in_([r.component_id for r in parts]))))
    views = {r["id"]: r for r in rows(tx, components)[0]}
    result["components"] = [
        dict(views[str(r.component_id)], quantity=r.quantity, part_key=r.part_key) for r in parts
    ]
    parents = list(
        tx.scalars(
            select(Product)
            .join(ProductComponent, ProductComponent.product_id == Product.id)
            .where(ProductComponent.component_id == p.id, Product.merged_into_id.is_(None))
        )
    )
    quantities = dict(
        tx.execute(
            select(ProductComponent.product_id, func.sum(ProductComponent.quantity))
            .where(ProductComponent.component_id == p.id)
            .group_by(ProductComponent.product_id)
        ).all()
    )
    result["used_in"] = [dict(r, quantity=quantities[UUID(r["id"])]) for r in rows(tx, parents)[0]]
    return result


def conditions(query, account_ids, state):
    result = []
    if account_ids:
        result.append(Offer.account_id.in_(account_ids))
    if state == "active":
        result.extend([Offer.archived.is_not(True), Offer.source_present.is_(True)])
    elif state == "archived":
        result.append(Offer.archived.is_(True))
    elif state == "missing":
        result.append(Offer.source_present.is_(False))
    if query:
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = "%" + escaped + "%"
        result.append(
            or_(
                exists(
                    select(CommerceItem.external_id).where(
                        CommerceItem.offer_id == Offer.id,
                        CommerceItem.payload.contains({"codes": [query], "deleted": False}),
                    )
                ),
                Offer.name.ilike(pattern, escape="\\"),
                Offer.article.ilike(pattern, escape="\\"),
                exists(
                    select(OfferCode.offer_id).where(OfferCode.offer_id == Offer.id, OfferCode.value == query)
                ),
                exists(
                    select(OfferRef.offer_id).where(OfferRef.offer_id == Offer.id, OfferRef.value == query)
                ),
                Offer.product_id.in_(
                    select(Product.id).where(
                        or_(
                            exists(
                                select(CommerceItem.external_id).where(
                                    CommerceItem.product_id == Product.id,
                                    CommerceItem.payload.contains({"codes": [query], "deleted": False}),
                                )
                            ),
                            Product.name.ilike(pattern, escape="\\"),
                            Product.article.ilike(pattern, escape="\\"),
                        )
                    )
                ),
                Offer.product_id.in_(select(ProductCode.product_id).where(ProductCode.value == query)),
            )
        )
    return result


def commerce_targets(source=0, *, present=False):
    return (
        select(func.coalesce(CommerceItem.product_id, Offer.product_id, CommerceItem.offer_id))
        .outerjoin(Offer, Offer.id == CommerceItem.offer_id)
        .where(
            CommerceItem.present if present else True,
            CommerceItem.source_id == source if source else True,
            CommerceItem.payload["deleted"].astext.is_distinct_from("true"),
        )
        .correlate(None)
    )


def _selection(*, commerce_source=None, query="", account_ids=(), state="all", kind="all", link_state="all"):
    cond = conditions(query, account_ids, state)
    product_filter = [Product.merged_into_id.is_(None)]
    if commerce_source is not None:
        targets = commerce_targets(commerce_source or 0, present=True)
        product_filter.append(Product.id.in_(targets))
    card_count = select(func.count(Offer.id)).where(Offer.product_id == Product.id).scalar_subquery()
    if link_state == "linked":
        product_filter.append(card_count > 1)
    elif link_state == "unlinked":
        product_filter.append(card_count <= 1)
    if kind == "composed":
        product_filter.append(Product.composition_kind.in_(("set", "kit")))
    elif kind != "all":
        product_filter.append(Product.composition_kind == kind)
    if state == "archived":
        product_filter.append(
            or_(
                Product.archived.is_(True),
                exists(select(Offer.id).where(Offer.product_id == Product.id, *cond)),
            )
        )
    elif state in ("active", "missing"):
        product_filter.append(Product.archived.is_(False))
        if state == "active":
            product_filter.append(
                or_(
                    ~exists(select(Offer.id).where(Offer.product_id == Product.id)),
                    exists(select(Offer.id).where(Offer.product_id == Product.id, *cond)),
                )
            )
    if account_ids or state == "missing":
        product_filter.append(
            exists(
                select(Offer.id).where(Offer.product_id == Product.id, *conditions("", account_ids, state))
            )
        )
    if query:
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = "%" + escaped + "%"
        product_filter.append(
            or_(
                exists(
                    select(CommerceItem.external_id).where(
                        CommerceItem.product_id == Product.id,
                        CommerceItem.payload.contains({"codes": [query], "deleted": False}),
                    )
                ),
                Product.name.ilike(pattern, escape="\\"),
                Product.article.ilike(pattern, escape="\\"),
                exists(
                    select(ProductCode.product_id).where(
                        ProductCode.product_id == Product.id, ProductCode.value == query
                    )
                ),
                exists(select(Offer.id).where(Offer.product_id == Product.id, *conditions(query, (), "all"))),
            )
        )
    if commerce_source is not None:
        cond.append(Offer.id.in_(targets))
    product_query = select(
        Product.id.label("id"),
        Product.created_at.label("created_at"),
        func.cast(True, Boolean).label("warehouse"),
        (card_count > 1).label("linked"),
    ).where(*product_filter)
    offer_query = select(
        Offer.id.label("id"),
        Offer.created_at.label("created_at"),
        func.cast(False, Boolean).label("warehouse"),
        func.cast(False, Boolean).label("linked"),
    ).where(Offer.product_id.is_(None), *cond)
    if link_state == "linked" or kind not in ("all", "ordinary"):
        offer_query = offer_query.where(False)
    union = product_query.union_all(offer_query).subquery()
    return union, product_filter, cond


def totals(tx, *, account_ids=(), commerce_source=None):
    union, _, _ = _selection(account_ids=account_ids, commerce_source=commerce_source)
    total, unlinked = tx.execute(
        select(func.count(), func.count().filter(union.c.linked.is_(False))).select_from(union)
    ).one()
    return {"all": total, "unlinked": unlinked}


def listing(
    tx,
    *,
    query="",
    account_ids=(),
    state="all",
    kind="all",
    page=1,
    size=30,
    linked_only=False,
    commerce_source=None,
    link_state="all",
):
    union, product_filter, cond = _selection(
        commerce_source=commerce_source,
        query=query,
        account_ids=account_ids,
        state=state,
        kind=kind,
        link_state="linked" if linked_only else link_state,
    )
    total = tx.scalar(select(func.count()).select_from(union))
    selected = tx.execute(
        select(union).order_by(union.c.created_at.desc(), union.c.id).offset((page - 1) * size).limit(size)
    ).all()
    return {
        "items": page_items(tx, selected),
        "total": total,
        "page": page,
        "pages": max(1, (total + size - 1) // size),
        "offer_count": tx.scalar(
            select(func.count())
            .select_from(Offer)
            .where(
                or_(
                    Offer.product_id.in_(select(Product.id).where(*product_filter)),
                    (Offer.product_id.is_(None) & and_(True, *cond)),
                )
            )
        ),
    }


def page_items(tx, selected):
    products = list(
        tx.scalars(select(Product).where(Product.id.in_([r.id for r in selected if r.warehouse])))
    )
    offers = list(tx.scalars(select(Offer).where(Offer.id.in_([r.id for r in selected if not r.warehouse]))))
    product_views, cards = rows(tx, products, offers)
    index = {r["id"]: r for r in product_views}
    for o in offers:
        c = cards[o.id]
        index[str(o.id)] = {
            "id": None,
            "offer_id": str(o.id),
            "name": o.name,
            "article": o.article,
            "image_url": o.image_url,
            "codes": c["codes"],
            "cards": [c],
            "own_codes": [],
            "composition_kind": "ordinary",
            "composition_active": False,
            "component_count": 0,
            "archived": o.archived is True,
        }
    return [index[str(r.id)] for r in selected]


def suggestions(tx, *, account_ids=(), query="", view="new", page=1, size=30):
    if view != "skipped":
        return exact_suggestions(tx, account_ids=account_ids, query=query, page=page, size=size)
    normalized = func.lower(func.trim(Offer.article))
    # Exclusions survive archival/disappearance, so an administrator can undo them.
    eligible = select(LinkSkip.article.label("article"))
    if account_ids:
        eligible = eligible.where(
            LinkSkip.article.in_(select(normalized).where(Offer.account_id.in_(account_ids)))
        )
    if query:
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        eligible = eligible.where(
            or_(
                LinkSkip.article.ilike("%" + escaped + "%", escape="\\"),
                LinkSkip.article.in_(select(normalized).where(*conditions(query, (), "all"))),
            )
        )
    articles = eligible.subquery()
    total = tx.scalar(select(func.count()).select_from(articles))
    values = list(
        tx.scalars(
            select(articles.c.article).order_by(articles.c.article).offset((page - 1) * size).limit(size)
        )
    )
    offers = list(
        tx.scalars(
            select(Offer)
            .where(normalized.in_(values), Offer.archived.is_not(True), Offer.source_present.is_(True))
            .order_by(Offer.account_id, Offer.id)
        )
    )
    products = list(
        tx.scalars(select(Product).where(Product.id.in_({o.product_id for o in offers if o.product_id})))
    )
    cards = rows(tx, products, offers)[1]
    groups = []
    for article in values:
        members = [cards[o.id] for o in offers if (o.article or "").strip().lower() == article]
        code_sets = {tuple(sorted(c["codes"])) for c in members if c["codes"]}
        groups.append(
            {
                "article": article,
                "cards": members,
                "name": members[0]["name"] if members else article,
                "different_codes": len(code_sets) > 1,
            }
        )
    return {"items": groups, "total": total, "page": page, "pages": max(1, (total + size - 1) // size)}


def exact_suggestions(tx, *, account_ids=(), query="", page=1, size=30):
    """Group cards by one shared identifier and merge identical sets of cards."""
    eligible = (
        select(Offer.id, Offer.account_id, Offer.product_id, Offer.article)
        .where(
            Offer.archived.is_not(True),
            Offer.source_present.is_(True),
            ~exists(select(LinkSkip.article).where(LinkSkip.article == func.lower(func.trim(Offer.article)))),
        )
        .cte()
    )
    matches = (
        select(func.array_agg(aggregate_order_by(eligible.c.id.distinct(), eligible.c.id)).label("offer_ids"))
        .select_from(eligible)
        .having(
            func.count(func.distinct(eligible.c.account_id)) > 1,
            or_(
                func.count(eligible.c.product_id) < func.count(),
                func.count(func.distinct(eligible.c.product_id)) > 1,
            ),
        )
    )
    if account_ids:
        matches = matches.having(func.bool_or(eligible.c.account_id.in_(account_ids)))
    if query:
        matches = matches.having(
            func.bool_or(eligible.c.id.in_(select(Offer.id).where(*conditions(query, (), "all"))))
        )
    article_groups = (
        matches.add_columns(eligible.c.article, literal(None, String).label("barcode"))
        .where(func.trim(eligible.c.article) != "")
        .group_by(eligible.c.article)
    )
    barcode_groups = (
        matches.add_columns(literal(None, String).label("article"), OfferCode.value.label("barcode"))
        .join(OfferCode, OfferCode.offer_id == eligible.c.id)
        .where(
            OfferCode.kind != "marketplace",
            func.trim(OfferCode.value) != "",
            ~func.upper(OfferCode.value).startswith("OZN"),
            ~func.upper(OfferCode.value).startswith("MRKT"),
        )
        .group_by(OfferCode.value)
    )
    candidates = article_groups.union_all(barcode_groups).subquery()
    unique = (
        select(
            candidates.c.offer_ids,
            func.min(candidates.c.article).label("article"),
            func.min(candidates.c.barcode).label("barcode"),
        )
        .group_by(candidates.c.offer_ids)
        .subquery()
    )
    total = tx.scalar(select(func.count()).select_from(unique))
    selected = list(
        tx.execute(
            select(unique)
            .order_by(unique.c.article, unique.c.barcode, unique.c.offer_ids)
            .offset((page - 1) * size)
            .limit(size)
        )
    )
    ids = {oid for group in selected for oid in group.offer_ids}
    offers = list(tx.scalars(select(Offer).where(Offer.id.in_(ids)).order_by(Offer.account_id, Offer.id)))
    products = list(
        tx.scalars(select(Product).where(Product.id.in_({o.product_id for o in offers if o.product_id})))
    )
    cards = rows(tx, products, offers)[1]
    groups = []
    for group in selected:
        members = [cards[o.id] for o in offers if o.id in group.offer_ids]
        key = hashlib.sha256(",".join(map(str, group.offer_ids)).encode()).hexdigest()
        code_sets = {tuple(c["codes"]) for c in members if c["codes"]}
        groups.append(
            {
                "key": key,
                "article": group.article,
                "barcode": group.barcode,
                "cards": members,
                "name": members[0]["name"],
                "different_codes": not group.barcode and len(code_sets) > 1,
            }
        )
    return {"items": groups, "total": total, "page": page, "pages": max(1, (total + size - 1) // size)}
