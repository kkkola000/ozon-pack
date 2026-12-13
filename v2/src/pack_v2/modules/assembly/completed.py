"""Today's physical completions and the administrator's local correction."""

from datetime import UTC, datetime

from sqlalchemy import select

from pack_v2.shared.errors import Conflict, Forbidden, NotFound

from .board import accounts, day_window
from .models import AssemblyLine, AssemblySession


def _accounts(service, actor, account_id):
    if actor.role not in ("owner", "admin"):
        raise Forbidden("Список собранных заказов доступен администратору и владельцу")
    labels = accounts(service, actor, account_id)
    return {account_id: labels[account_id]} if account_id else labels


def _finished(window):
    start, end = window
    return select(AssemblySession).where(
        AssemblySession.status == "ready",
        AssemblySession.finished_at >= start,
        AssemblySession.finished_at < end,
    )


def list_today(service, actor, account_id):
    labels = _accounts(service, actor, account_id)
    window = day_window(datetime.now(UTC))
    with service.db.transaction(actor) as tx:
        sessions = tx.scalars(
            _finished(window)
            .where(AssemblySession.account_id.in_(labels))
            .distinct(AssemblySession.shipment_id)
            .order_by(
                AssemblySession.shipment_id, AssemblySession.finished_at.desc(), AssemblySession.id.desc()
            )
        ).all()
        shipments = service.orders.packing_completed_shipments(tx, [row.shipment_id for row in sessions])
        sessions = sorted(
            (row for row in sessions if row.shipment_id in shipments),
            key=lambda row: (row.finished_at, row.id),
            reverse=True,
        )
        items = {row.id: [] for row in sessions}
        photos = {item.id: item.image_url for shipment in shipments.values() for item in shipment.items}
        for line in tx.scalars(
            select(AssemblyLine)
            .where(AssemblyLine.session_id.in_(items))
            .order_by(AssemblyLine.source_line_id)
        ):
            items[line.session_id].append(
                {
                    "name": line.name,
                    "article": line.article,
                    "quantity": line.quantity,
                    "image_url": photos.get(line.item_id),
                }
            )
        return {
            "scope": labels[account_id].title if account_id else "Все заказы",
            "rows": [
                {
                    "id": row.id,
                    "posting_number": row.posting_number,
                    "secondary_number": shipments[row.shipment_id].secondary_number,
                    "account": labels[row.account_id],
                    "warehouse": shipments[row.shipment_id].warehouse_name,
                    "finished_at": row.finished_at,
                    "items": items[row.id],
                }
                for row in sessions
            ],
        }


def remove_today(service, actor, session_id, account_id):
    labels = _accounts(service, actor, account_id)
    with service.db.transaction(actor) as tx:
        saved = tx.get(AssemblySession, session_id)
        if saved is None or saved.account_id not in labels:
            raise NotFound("Отметка сборки не найдена")
        service.orders.packing_lock(tx, saved.shipment_id)
        tx.refresh(saved, with_for_update=True)
        window = day_window(datetime.now(UTC))
        if (
            not saved.finished_at
            or not window[0] <= saved.finished_at < window[1]
            or not service.orders.packing_unsplit_ids(tx, [saved.shipment_id])
        ):
            raise Conflict("Отметка больше не входит в список за сегодня. Откройте список заново")
        if saved.status == "cancelled":
            return
        latest = tx.scalar(
            _finished(window)
            .where(AssemblySession.shipment_id == saved.shipment_id)
            .order_by(AssemblySession.finished_at.desc(), AssemblySession.id.desc())
            .limit(1)
        )
        if latest is None or latest.id != session_id:
            raise Conflict("Отметка изменилась. Откройте список заново")
        service.guard_return(
            tx, saved.order_id, message="Заказ открыт у сборщика. Дождитесь завершения сборки"
        )
        service.reset_local(tx, actor, saved.shipment_id, finished_window=window)
