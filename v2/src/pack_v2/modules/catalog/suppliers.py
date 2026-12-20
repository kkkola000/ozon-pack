"""Atomic supplier snapshots and conservative matching against the warehouse catalog."""

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import delete, insert, select

from pack_v2.infrastructure.jobs import Queue, enqueue
from pack_v2.shared.errors import DomainError

from . import supplier_feed
from .commerce import match_index
from .models import CommerceItem, Offer, Product, Supplier, SupplierLine


def index(tx):
    articles, codes = match_index(tx)
    owners = dict(
        tx.execute(
            select(Offer.id, Offer.product_id).where(Offer.archived.is_not(True), Offer.source_present)
        ).all()
    )
    products = set(tx.scalars(select(Product.id).where(~Product.archived, Product.merged_into_id.is_(None))))
    valid = products | {oid for oid, pid in owners.items() if not pid}
    for product, offer, payload in tx.execute(
        select(CommerceItem.product_id, CommerceItem.offer_id, CommerceItem.payload)
    ):
        if payload.get("deleted"):
            continue
        pid = product or owners.get(offer)
        if (pid or offer) not in valid:
            continue
        pair = (pid, None) if pid else (None, offer)
        if payload.get("article"):
            articles[payload["article"]].add(pair)
        for code in payload.get("codes", []):
            codes[code].add(pair)
    return articles, codes, valid


def matches(idx, line):
    articles, codes, valid = idx
    pairs = set(articles.get(line["article"], ())) | set(codes.get(line["barcode"], ()))
    return {p or o for p, o in pairs if (p or o) in valid}


def snapshot(tx, source, rows):
    idx = index(tx)
    manual = dict(
        tx.execute(
            select(SupplierLine.key, SupplierLine.target).where(
                SupplierLine.supplier == source.id, SupplierLine.manual
            )
        ).all()
    )
    batch = []
    for item in rows:
        key = hashlib.sha256((item["article"] + "\0" + item["barcode"]).encode()).hexdigest()
        candidates = matches(idx, item)
        chosen = manual.get(key)
        confirmed = chosen in candidates
        target = chosen if confirmed else next(iter(candidates)) if len(candidates) == 1 else None
        batch.append(dict(supplier=source.id, key=key, target=target, manual=confirmed, data=item))
    tx.flush()
    tx.execute(delete(SupplierLine).where(SupplierLine.supplier == source.id))
    tx.execute(insert(SupplierLine.__table__), batch)
    source.config = {**source.config, "count": len(batch), "last": datetime.now(UTC).isoformat(), "error": ""}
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

    def schedule(self, minutes=None):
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
