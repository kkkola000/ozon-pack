"""Atomic supplier snapshots and conservative matching against the warehouse catalog."""

import hashlib
from datetime import UTC, datetime, timedelta
from typing import NamedTuple
from uuid import UUID, uuid4

from sqlalchemy import delete, insert, select

from pack_v2.infrastructure.jobs import Queue, enqueue
from pack_v2.shared.errors import DomainError

from . import supplier_feed
from .commerce import match_index
from .locking import lock
from .models import CommerceItem, Offer, Product, Supplier, SupplierLine


class MatchIndex(NamedTuple):
    articles: dict
    codes: dict
    valid: set
    commerce: set
    redirects: dict


def index(tx):
    articles, codes = match_index(tx)
    owners = dict(
        tx.execute(
            select(Offer.id, Offer.product_id).where(Offer.archived.is_not(True), Offer.source_present)
        ).all()
    )
    products = set(tx.scalars(select(Product.id).where(~Product.archived, Product.merged_into_id.is_(None))))
    valid = products | {oid for oid, pid in owners.items() if not pid}
    commerce = set()
    redirects = {oid: pid for oid, pid in owners.items() if pid}
    redirects.update(
        tx.execute(
            select(Product.id, Product.merged_into_id).where(Product.merged_into_id.is_not(None))
        ).all()
    )
    for product, offer, payload in tx.execute(
        select(CommerceItem.product_id, CommerceItem.offer_id, CommerceItem.payload).where(
            CommerceItem.present
        )
    ):
        if payload.get("deleted"):
            continue
        pid = product or owners.get(offer)
        if (pid or offer) not in valid:
            continue
        commerce.add(pid or offer)
        pair = (pid, None) if pid else (None, offer)
        if payload.get("article"):
            articles[payload["article"]].add(pair)
        for code in payload.get("codes", []):
            codes[code].add(pair)
    return MatchIndex(articles, codes, valid, commerce, redirects)


def matches(idx, line):
    articles, codes, valid, commerce, _ = idx
    candidates = set()
    for pairs in (
        articles.get(line.get("article"), ()),
        codes.get(supplier_feed.barcode(line.get("barcode", "")), ()),
    ):
        # An unlinked marketplace card repeating the same identifier is not
        # a second warehouse product. Keep conflicts between real products.
        targets = {p or o for p, o in pairs if (p or o) in valid}
        if targets & commerce:
            targets = {p or o for p, o in pairs if (p or o) in valid and (p is not None or o in commerce)}
        candidates.update(targets)
    return candidates


def current_target(idx, target):
    seen = set()
    while target in idx.redirects and target not in seen:
        seen.add(target)
        target = idx.redirects[target]
    return target if target in idx.valid else None


def identity(item):
    return item.get("article", ""), supplier_feed.barcode(item.get("barcode", ""))


def snapshot(tx, source, rows):
    lock(tx, shared=True)
    idx = index(tx)
    previous = {}
    for data, target, manual in tx.execute(
        select(SupplierLine.data, SupplierLine.target, SupplierLine.manual).where(
            SupplierLine.supplier == source.id, SupplierLine.target.is_not(None)
        )
    ):
        previous.setdefault(identity(data), set()).add((current_target(idx, target), manual))
    batch = []
    for item in rows:
        key = hashlib.sha256((item["article"] + "\0" + item["barcode"]).encode()).hexdigest()
        candidates = matches(idx, item)
        prior = previous.get(identity(item), set())
        chosen, manual = next(iter(prior)) if len(prior) == 1 else (None, False)
        confirmed = bool(chosen and manual)
        target = chosen if confirmed or chosen in candidates else None
        if target is None and len(candidates) == 1:
            target = next(iter(candidates))
        batch.append(dict(supplier=source.id, key=key, target=target, manual=confirmed, data=item))
    tx.flush()
    tx.execute(delete(SupplierLine).where(SupplierLine.supplier == source.id))
    tx.execute(insert(SupplierLine.__table__), batch)
    source.config = {
        **source.config,
        "stable_links": True,
        "count": len(batch),
        "last": datetime.now(UTC).isoformat(),
        "error": "",
    }
    source.revision = uuid4()
    source.due = next_run(source)


def next_run(source):
    if source.link and source.config["minutes"]:
        return datetime.now(UTC) + timedelta(minutes=source.config["minutes"])


def read(config, data=None, url=None):
    try:
        if data is None:
            data = supplier_feed.download(url)
        return supplier_feed.parse(
            data, config["fields"], config["header"], positional=config.get("positional", False)
        )
    except DomainError:
        raise
    except Exception as exc:
        raise DomainError("Проверьте ссылку, формат файла и названия полей") from exc


class SupplierSync:
    def __init__(self, db, box):
        self.db, self.box = db, box

    def repair(self):
        # One supplier per tick. Do not download or replace the saved price list.
        with self.db.transaction() as tx:
            src = tx.scalar(
                select(Supplier)
                .where(Supplier.config["stable_links"].astext.is_(None))
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if src is None:
                return
            lock(tx, shared=True)
            idx = index(tx)
            for line in tx.scalars(select(SupplierLine).where(SupplierLine.supplier == src.id)):
                if line.target:
                    line.target = current_target(idx, line.target) or line.target
                elif not line.manual:
                    candidates = matches(idx, line.data)
                    if len(candidates) == 1:
                        line.target = next(iter(candidates))
            src.config = {**src.config, "stable_links": True}

    def schedule(self, minutes=None):
        from .auto_match import reconcile

        with self.db.transaction() as tx:
            reconcile(tx)
        self.repair()
        with self.db.transaction() as tx:
            for src in tx.scalars(
                select(Supplier).where(Supplier.due <= datetime.now(UTC)).with_for_update(skip_locked=True)
            ):
                enqueue(
                    tx,
                    "supplier.sync",
                    f"supplier:{src.id}:{src.due.isoformat()}",
                    {"id": str(src.id), "rev": str(src.revision)},
                )
                src.due = next_run(src)

    def perform(self, job):
        sid = UUID(job.payload["id"])
        with self.db.transaction() as tx:
            src = tx.get(Supplier, sid)
        error = ""
        if src and str(src.revision) == job.payload["rev"] and src.link:
            try:
                rows = read(src.config, url=self.box.open(src.link).decode())
            except DomainError as exc:
                error = str(exc)
            except Exception:
                error = "Проверьте сохранённую ссылку"
            with self.db.transaction() as tx:
                saved = tx.get(Supplier, sid, with_for_update=True)
                if saved and saved.revision == src.revision:
                    if error:
                        saved.config = {**saved.config, "error": error}
                    else:
                        snapshot(tx, saved, rows)
                Queue.finish_in(tx, job, failed=bool(error))
        else:
            Queue(self.db).finish(job)


def purchase_lookup(tx, account_id):
    """Use confirmed supply targets first, then unique exact catalog identifiers."""
    from collections import defaultdict

    from .models import SupplyArchive

    costs = defaultdict(set)
    archived = set(tx.scalars(select(SupplyArchive.target)))
    for target, raw in tx.execute(
        select(SupplierLine.target, SupplierLine.data["cost"].astext).where(SupplierLine.target.is_not(None))
    ):
        value = supplier_feed.amount(raw)
        if value is not None and 0 <= value < 10**16 and target not in archived:
            costs[target].add(value)

    idx = index(tx)
    cards, codes = _report_cards(tx, account_id)

    def lookup(external, article):
        oid, pid = cards.get(external, (None, None))
        target = pid or oid
        if target in archived:
            return None, "В архиве"
        if not pid and target not in costs:
            candidates = matches(idx, {"article": article})
            for code in codes.get(oid, ()):
                candidates.update(matches(idx, {"barcode": code}))
            candidates.discard(oid)
            if len(candidates) > 1:
                return None, "Несколько совпадений"
            target = next(iter(candidates), None)
        values = costs.get(target)
        if not values or target not in idx.valid:
            return None, "Нет закупочной цены"
        if len(values) > 1:
            return None, "Разные закупочные цены"
        return next(iter(values)), ""

    return lookup


def _report_cards(tx, account_id):
    from collections import defaultdict

    from .models import OfferCode, OfferRef

    cards = {}
    codes = defaultdict(set)
    for external, oid, pid, code in tx.execute(
        select(OfferRef.value, Offer.id, Offer.product_id, OfferCode.value)
        .join_from(OfferRef, Offer, Offer.id == OfferRef.offer_id)
        .outerjoin(OfferCode, (OfferCode.offer_id == Offer.id) & (OfferCode.kind != "marketplace"))
        .where(
            OfferRef.account_id == account_id,
            OfferRef.kind == "product_id",
            Offer.source_present,
            Offer.archived.is_not(True),
        )
    ):
        cards[external] = (oid, pid)
        if code:
            codes[oid].add(code)

    return cards, codes


def commerce_price_lookup(tx, account_id):
    from collections import defaultdict
    from decimal import Decimal

    from .models import CommerceSettings

    selected = {}
    for source, config in tx.execute(select(CommerceSettings.id, CommerceSettings.config)):
        types = config.get("types", {})
        selected[source] = config.get("price") or (next(iter(types)) if len(types) == 1 else None)
    if not any(selected.values()):
        return lambda external, article: None

    idx = index(tx)
    cards, codes = _report_cards(tx, account_id)
    prices = defaultdict(set)
    variants = set()
    records = []
    for source, external, pid, oid, amounts, deleted in tx.execute(
        select(
            CommerceItem.source_id,
            CommerceItem.external_id,
            CommerceItem.product_id,
            CommerceItem.offer_id,
            CommerceItem.payload["prices"],
            CommerceItem.payload["deleted"],
        ).where(CommerceItem.present)
    ):
        target = current_target(idx, pid or oid)
        if not target or deleted:
            continue
        if "#" in external:
            variants.add((source, target, external.split("#")[0]))
        price = (amounts or {}).get(selected.get(source))
        if price:
            records.append((source, target, external, price))
    for source, target, external, (amount, currency) in records:
        if (source, target, external) in variants:
            continue
        unit = currency.upper()
        if unit in ("RUR", "РУБ", "643"):
            unit = "RUB"
        prices[target].add((Decimal(amount), unit))

    def lookup(external, article):
        oid, pid = cards.get(external, (None, None))
        target = pid or oid
        if not pid and target not in idx.commerce:
            candidates = matches(idx, {"article": article})
            for code in codes.get(oid, ()):
                candidates.update(matches(idx, {"barcode": code}))
            candidates.discard(oid)
            if len(candidates) != 1:
                return None
            target = candidates.pop()
        values = prices.get(target)
        if values and len(values) == 1:
            amount, unit = next(iter(values))
            if amount > 0 and unit:
                return str(amount), unit
        return None

    return lookup
