"""Revisit exact matches after catalog changes, independently of import order."""

from collections import defaultdict
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert

from .locking import lock
from .models import (
    CatalogSync,
    LinkSkip,
    MatchPending,
    Offer,
    Product,
    StockNorm,
    SupplierLine,
    SupplyArchive,
)


def request_matching(tx):
    tx.execute(insert(MatchPending).values(id=1).on_conflict_do_nothing())


def groups(idx):
    # Only join sets with a direct identifier common to every member.
    # Never infer A=C from A sharing an article with B and B sharing a code with C.
    buckets = set()
    for mapping in (idx.articles, idx.codes):
        for key, pairs in mapping.items():
            if not key.strip():
                continue
            members = frozenset(p or o for p, o in pairs)
            if len(members) > 1:
                buckets.add(members)
    largest = {}
    for members in buckets:
        for key in members:
            if len(members) > len(largest.get(key, ())):
                largest[key] = members
    conflicts = set()
    for members in buckets:
        for key in members:
            if not members <= largest[key]:
                conflicts.add(key)
    for members in buckets:
        if not conflicts.intersection(members) and all(largest[key] == members for key in members):
            yield members


def link_cards(tx, idx):
    skipped = set(tx.scalars(select(LinkSkip.article)))
    cards = {
        o.id: o
        for o in tx.scalars(
            select(Offer).where(Offer.source_present, Offer.archived.is_not(True)).order_by(Offer.id)
        )
    }
    occupied = defaultdict(set)
    for card in cards.values():
        if card.product_id:
            occupied[card.product_id].add(card.account_id)
    norms = {r.target: r for r in tx.scalars(select(StockNorm))}
    archive = {r.target: r for r in tx.scalars(select(SupplyArchive))}
    redirects = {}
    for members in groups(idx):
        products = members - cards.keys()
        if len(products) > 1:
            continue
        offers = [cards[k] for k in sorted(members - products)]
        if not offers or any(
            o.auto_match_disabled or (o.article or "").strip().lower() in skipped for o in offers
        ):
            continue
        accounts = {o.account_id for o in offers}
        if len(accounts) != len(offers):
            continue
        if len(members.intersection(norms)) > 1 or len(members.intersection(archive)) > 1:
            continue
        if products:
            pid = next(iter(products))
            if accounts & occupied[pid]:
                continue
            product = tx.get(Product, pid)
            if (product.article or "").strip().lower() in skipped:
                continue
        else:
            main = offers[0]
            product = Product(
                id=uuid4(),
                name=main.name,
                article=(main.article or "")[:200] or None,
                use_source_name=True,
                use_source_article=True,
                revision=0,
            )
            tx.add(product)
            tx.flush([product])
        if not product.main_offer_id:
            product.main_offer_id = offers[0].id
        product.revision += 1
        for card in offers:
            card.product_id = product.id
            card.revision += 1
            redirects[card.id] = product.id
            for rows in (norms, archive):
                if card.id in rows:
                    rows[card.id].target = product.id
    return redirects


def reconcile(tx):
    from .suppliers import index, matches

    if not tx.get(MatchPending, 1):
        return
    lock(tx)
    if tx.scalar(select(CatalogSync.id).where(CatalogSync.status == "running").limit(1)):
        return
    if not tx.execute(delete(MatchPending).where(MatchPending.id == 1)).rowcount:
        return
    idx = index(tx)
    redirects = link_cards(tx, idx)
    if redirects:
        tx.flush()
        idx = index(tx)
    lines = select(SupplierLine)
    if not redirects:
        lines = lines.where(SupplierLine.target.is_(None))
    for line in tx.scalars(lines):
        if line.target:
            line.target = redirects.get(line.target, line.target)
        elif not line.manual:
            choices = matches(idx, line.data)
            if len(choices) == 1:
                line.target = next(iter(choices))
