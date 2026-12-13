"""Read-only assembly board. Counts and sheets share the same untruncated queue."""

from dataclasses import asdict
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select

from pack_v2.shared.errors import NotFound

from .models import ACTIVE, AssemblySession


def accounts(service, actor, account_id=None):
    actor.require("pack")
    labels = {
        a.id: a
        for a in service.connections.account_labels(actor, section="pack")
        if a.active and a.marketplace in ("ozon", "yandex", "avito", "wildberries")
    }
    if account_id and account_id not in labels:
        raise NotFound("Кабинет недоступен для сборки")
    return labels


def queue_count(service, actor):
    labels = accounts(service, actor)
    with service.db.transaction(actor) as tx:
        candidates = service.orders.packing_queue_state(tx, labels)
        if not candidates:
            return 0
        completed = set(
            tx.execute(
                select(
                    AssemblySession.shipment_id,
                    AssemblySession.source_revision,
                    AssemblySession.credential_revision,
                ).where(AssemblySession.shipment_id.in_(candidates), AssemblySession.status == "ready")
            ).all()
        )
        return sum(
            (sid, revision, labels[aid].credential_revision) not in completed
            for sid, (aid, revision) in candidates.items()
        )


def day_window(now):
    moscow = ZoneInfo("Europe/Moscow")
    start = datetime.combine(now.astimezone(moscow).date(), time.min, moscow).astimezone(UTC)
    return start, start + timedelta(days=1)


def board(service, actor, account_id=None, *, run_ids=None):
    labels = accounts(service, actor, account_id)
    now = datetime.now(UTC)
    start, end = day_window(now)
    with service.db.transaction(actor) as tx:
        rows = service.orders.packing_board(tx, labels)
        revisions = service.orders.packing_revisions(tx, [r.id for r in rows])
        sessions = list(
            tx.scalars(
                select(AssemblySession).where(
                    AssemblySession.account_id.in_(labels),
                    or_(
                        AssemblySession.shipment_id.in_([r.id for r in rows]),
                        AssemblySession.finished_at.between(start, end),
                    ),
                )
            )
        )
        completed = {
            (s.shipment_id, s.source_revision, s.credential_revision) for s in sessions if s.status == "ready"
        }
        today = {
            s.shipment_id: s.account_id
            for s in sessions
            if s.status == "ready" and s.finished_at and start <= s.finished_at < end
        }
        unsplit = service.orders.packing_unsplit_ids(tx, today)
        today = {sid: aid for sid, aid in today.items() if sid in unsplit}
        active = {
            s.shipment_id: s
            for s in sessions
            if s.status in ACTIVE and (s.status == "preparing" or s.lease_until > now)
        }
        counts = {aid: 0 for aid in labels}
        queue = []
        for row in rows:
            label = labels[row.account_id]
            # Assembly revisions, not every metadata refresh, invalidate a completion proof.
            if (row.id, revisions[row.id], label.credential_revision) in completed:
                continue
            counts[row.account_id] += 1
            if account_id and row.account_id != account_id:
                continue
            owner = active.get(row.id)
            queue.append(
                {
                    "id": str(row.id),
                    "posting_number": row.posting_number,
                    "secondary_number": row.secondary_number,
                    "account_id": str(row.account_id),
                    "account_title": label.title,
                    "marketplace": label.marketplace,
                    "warehouse": row.warehouse_name,
                    "state": row.state,
                    "source_status": row.source_status,
                    "source_substatus": row.source_substatus,
                    "deadline": row.deadline,
                    "quantity": sum(item.quantity for item in row.items),
                    "items": [asdict(item) for item in row.items],
                    "busy": bool(owner),
                    "mine": bool(owner and owner.user_id == actor.id),
                }
            )
        selected = [account_id] if account_id else list(labels)
        return {
            "accounts": [
                {"id": str(aid), "title": a.title, "marketplace": a.marketplace, "count": counts[aid]}
                for aid, a in labels.items()
            ],
            "all_count": sum(counts.values()),
            "count": sum(counts[aid] for aid in selected),
            "assembled": len({sid for sid, aid in today.items() if aid in selected}),
            "queue": queue,
            "syncs": service.orders.packing_syncs(
                tx, {aid: labels[aid] for aid in selected}, run_ids=run_ids
            ),
        }


def sheet_rows(queue):
    merged = {}
    for shipment in queue:
        for item in shipment["items"]:
            key = (shipment["account_id"], str(item["offer_id"] or item["id"]))
            row = merged.setdefault(
                key,
                {
                    "name": item["name"],
                    "article": item["article"],
                    "image_url": item["image_url"],
                    "account_title": shipment["account_title"],
                    "marketplace": shipment["marketplace"],
                    "quantity": 0,
                    "postings": set(),
                    "warehouses": set(),
                },
            )
            row["quantity"] += item["quantity"]
            row["postings"].add(shipment["posting_number"])
            if shipment["warehouse"]:
                row["warehouses"].add(shipment["warehouse"])
    return [
        dict(row, postings=sorted(row["postings"]), warehouses=sorted(row["warehouses"]))
        for row in merged.values()
    ]
