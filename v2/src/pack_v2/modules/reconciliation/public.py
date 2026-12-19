"""Manual Ozon list reads, isolated from shipping, stock and warehouse orders."""

from datetime import UTC, datetime, time, timedelta
from functools import partial
from hashlib import sha256
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, insert, select
from sqlalchemy.dialects.postgresql import insert as upsert

from pack_v2.infrastructure.models import AuditEvent
from pack_v2.integrations.public import AccountSync, ReadError
from pack_v2.shared.errors import Conflict, DomainError, Forbidden, NotFound

from . import queries, workbook
from .models import ManualStatus, Posting, ReconciliationSync, Statement, StatementLine

MSK = ZoneInfo("Europe/Moscow")


class Reconciliation:
    def __init__(self, db, connections, catalog):
        self.db, self.connections, self.catalog = db, connections, catalog
        self.sync = self._coordinator()

    def accounts(self, actor):
        actor.require("reports")
        return [
            a
            for a in self.connections.account_labels(actor, section="reports")
            if a.marketplace == "ozon" and (actor.account_ids is None or a.id in actor.account_ids)
        ]

    def _account(self, actor, account_id):
        actor.require("reports")
        actor.require_account(account_id)
        if not any(a.id == account_id for a in self.accounts(actor)):
            raise NotFound("Кабинет Ozon не найден")

    def _coordinator(self, since=None, until=None):
        def prepare(tx, source, automatic, now):
            if automatic or source.marketplace != "ozon" or since is None or until is None:
                raise DomainError("Для сверки выберите кабинет Ozon и период вручную")
            return {"since": since, "until": until}

        def reuse(run):
            if (run.since, run.until) != (since, until):
                raise Conflict("Для этого кабинета уже загружается другой период. Дождитесь завершения")

        return AccountSync(
            self.db,
            self.connections,
            ReconciliationSync,
            kind="reconciliation.sync",
            dataset="shipments",
            section="reports",
            prepare_run=prepare,
            validate_reuse=reuse,
            context_values=lambda run: {"since": run.since, "until": run.until},
        )

    @staticmethod
    def _validate_period(since, until):
        if not since or not until or since > until or until > datetime.now(MSK).date() or since.year < 2000:
            raise DomainError("Укажите обе даты в правильном порядке по сегодняшний день включительно")

    def request(self, actor, account_id, since, until):
        self._account(actor, account_id)
        self._validate_period(since, until)
        start = datetime.combine(since, time.min, MSK).astimezone(UTC)
        end = datetime.combine(until, time.max, MSK).astimezone(UTC)
        return self._coordinator(start, end).request_sync(actor, account_id, section_access=True)[0]

    def status(self, actor, account_id):
        self._account(actor, account_id)
        view = next((v for v in self.sync.sync_status(actor) if v.account_id == account_id), None)
        if not view:
            return None
        with self.db.transaction(actor) as tx:
            run = tx.get(ReconciliationSync, view.id)
            return dict(
                id=view.id,
                status=view.status,
                error=view.error,
                retry_at=view.retry_at,
                items=view.items,
                pages=view.pages,
                finished_at=view.finished_at,
                since=run.since.astimezone(MSK).date(),
                until=run.until.astimezone(MSK).date(),
            )

    def perform(self, job):
        self.sync.perform(job, self._read)

    @staticmethod
    def _read(context, reader):
        if context.source.marketplace != "ozon":
            raise DomainError("Сверка поддерживается только для Ozon")
        start, end = context.values["since"], context.values["until"]
        returns_error = None
        # Millisecond-precise contiguous windows; never request an individual posting per Excel row.
        while start <= end:
            stop = min(start + timedelta(days=30) - timedelta(milliseconds=1), end)
            final = False
            for page in reader.iter_shipments(start, stop, states=None):
                if final:
                    raise ReadError("invalid_response")
                delivered = [item.source_id for item in page.items if item.state == "delivered"]
                returns = None
                if delivered and not returns_error:
                    try:
                        # The return can occur months after shipment. Query by full posting number.
                        returns = reader.client_return_statuses(delivered)
                    except ReadError as exc:
                        # Finish the shipment read even if the key cannot read returns.
                        returns_error = exc.at("/v1/returns/list")
                context.page(page, partial(_save_page, returns=returns))
                final = page.is_last
            if not final:
                raise ReadError("incomplete")
            start = stop + timedelta(milliseconds=1)
        if returns_error:
            raise returns_error

    def upload(self, actor, account_id, data):
        self._account(actor, account_id)
        if actor.warehouse_ids is not None:
            raise Forbidden("Для изменения отчёта нужен доступ ко всем складам кабинета")
        report = workbook.read(data)
        with self.db.transaction(actor) as tx:
            # Serialize competing imports and deletes for this account only.
            self.connections.source_for_sync(tx, account_id)
            same = tx.get(Statement, (account_id, report.number))
            if same and same.digest == report.digest:
                return {"number": same.number, "postings": same.postings, "duplicate": True}
            if same or tx.scalar(
                select(Statement.number)
                .where(
                    Statement.account_id == account_id,
                    Statement.since <= report.until,
                    Statement.until >= report.since,
                )
                .limit(1)
            ):
                raise Conflict(
                    "Отчёт за этот период уже загружен. Чтобы заменить его, сначала очистите прежний отчёт"
                )
            count = len({r["number"] for r in report.lines})
            tx.add(
                Statement(
                    account_id=account_id,
                    number=report.number,
                    issued_on=report.issued_on,
                    since=report.since,
                    until=report.until,
                    digest=report.digest,
                    postings=count,
                )
            )
            tx.flush()
            tx.execute(
                insert(StatementLine),
                [dict(row, account_id=account_id, statement=report.number) for row in report.lines],
            )
            tx.add(
                AuditEvent(
                    actor_id=actor.id,
                    kind="reconciliation_imported",
                    details={"account_id": str(account_id), "report": report.number, "items": count},
                )
            )
            return {"number": report.number, "postings": count, "duplicate": False}

    def clear(self, actor, account_id, number, digest):
        self._account(actor, account_id)
        if actor.warehouse_ids is not None:
            raise Forbidden("Для изменения отчёта нужен доступ ко всем складам кабинета")
        with self.db.transaction(actor) as tx:
            self.connections.source_for_sync(tx, account_id)
            saved = tx.get(Statement, (account_id, number), with_for_update=True)
            if not saved or saved.digest != digest:
                raise Conflict("Отчёт уже удалён или изменился. Обновите страницу")
            tx.add(
                AuditEvent(
                    actor_id=actor.id,
                    kind="reconciliation_cleared",
                    details={"account_id": str(account_id), "report": number, "items": saved.postings},
                )
            )
            tx.delete(saved)  # Only this statement's lines cascade. Ozon observations are independent.

    def _order_selection(self, tx, account_id, since, until):
        if since is not None or until is not None:
            self._validate_period(since, until)
        # Enqueue and page writes lock this account too, so the checked set
        # cannot change between confirmation and deletion.
        self.connections.source_for_sync(tx, account_id)
        run = tx.scalar(
            select(ReconciliationSync)
            .where(ReconciliationSync.account_id == account_id)
            .order_by(ReconciliationSync.created_at.desc(), ReconciliationSync.id.desc())
            .limit(1)
        )
        if run and run.status in ("queued", "running", "retrying"):
            raise Conflict("Дождитесь завершения загрузки заказов Ozon")
        count = func.count()
        columns = [count.label("all")]
        if since is not None:
            columns.append(count.filter(Posting.sent_on.between(since, until)).label("period"))
        sizes = (
            tx.execute(select(*columns).select_from(Posting).where(Posting.account_id == account_id))
            .mappings()
            .one()
        )
        # A new load may replace all orders while leaving the count unchanged.
        result = {}
        for scope, size in sizes.items():
            interval = f"{since}/{until}" if scope == "period" else "all"
            snapshot = f"{account_id}:{run.id if run else None}:{interval}:{size}"
            result[scope] = {"count": size, "digest": sha256(snapshot.encode()).hexdigest()}
        return result

    def preview_clear_orders(self, actor, account_id, since=None, until=None):
        self._account(actor, account_id)
        with self.db.transaction(actor) as tx:
            return self._order_selection(tx, account_id, since, until)

    def clear_orders(self, actor, account_id, scope, digest, since=None, until=None):
        self._account(actor, account_id)
        filters = [Posting.account_id == account_id]
        if scope == "period" and since and until:
            filters.append(Posting.sent_on.between(since, until))
        elif scope != "all" or since is not None or until is not None:
            raise DomainError("Укажите обе даты или выберите «За всё время»")
        with self.db.transaction(actor) as tx:
            selection = self._order_selection(tx, account_id, since, until)[scope]
            if not selection["count"] or digest != selection["digest"]:
                raise Conflict("Заказы изменились. Откройте окно очистки заново")
            removed = tx.execute(delete(Posting).where(*filters)).rowcount
            if removed != selection["count"]:
                raise Conflict("Количество заказов изменилось. Откройте окно очистки заново")
            period = f"{since:%d.%m.%Y} — {until:%d.%m.%Y} МСК" if since else "За всё время"
            tx.add(
                AuditEvent(
                    actor_id=actor.id,
                    kind="reconciliation_orders_cleared",
                    details={
                        "account_id": str(account_id),
                        "items": removed,
                        "message": f"{period} · Удалено отправлений из сверки — {removed}",
                        "scope": scope,
                        "since": since.isoformat() if since else None,
                        "until": until.isoformat() if until else None,
                    },
                )
            )
            return removed

    def edit_status(self, actor, account_id, version, kind, label, color, *, reset=False, posting="", sku=""):
        self._account(actor, account_id)
        if kind not in ("sale", "return"):
            raise DomainError("Выберите реализацию или возврат")
        label = " ".join(label.split())
        if reset:
            label = color = None
        elif not label or len(label) > 60 or "\x00" in label or color not in ("green", "blue", "red"):
            raise DomainError("Введите название статуса до 60 символов и выберите цвет")
        with self.db.transaction(actor) as tx:
            self.connections.source_for_sync(tx, account_id)
            if posting or sku:
                if not posting or not sku or "\x00" in posting + sku or len(posting) > 256 or len(sku) > 64:
                    raise DomainError("Проверьте номер отправления и SKU")
                _edit_manual(tx, actor, account_id, posting, sku, kind, version, label, color, reset)
                return
            if version is None:
                raise DomainError("Выберите товар или строку отчёта")
            line = tx.scalar(
                select(StatementLine)
                .where(StatementLine.account_id == account_id, StatementLine.version == version)
                .with_for_update()
            )
            if not line:
                raise Conflict("Строка отчёта изменилась или удалена. Обновите страницу")
            if not (line.sold if kind == "sale" else line.returned):
                raise DomainError("В отчёте нет такой операции")
            if kind == "sale":
                line.sale_label, line.sale_color = label, color
            else:
                line.return_label, line.return_color = label, color
            line.version = uuid4()
            tx.add(
                AuditEvent(
                    actor_id=actor.id,
                    kind="reconciliation_status_reset" if reset else "reconciliation_status_edited",
                    details={
                        "account_id": str(account_id),
                        "report": line.statement,
                        "posting_number": line.number,
                        "sku": line.sku,
                        "operation": kind,
                    },
                )
            )

    def listing(self, actor, account_id, **filters):
        self._account(actor, account_id)
        with self.db.transaction(actor) as tx:
            return queries.listing(tx, self.catalog, account_id, **filters)


def _edit_manual(tx, actor, account_id, number, sku, kind, version, label, color, reset):
    # The account lock also serializes first writes, for which there is no version yet.
    if not tx.scalar(select(queries.product_exists(account_id, number, sku))):
        raise Conflict("Товара больше нет в сверке. Обновите страницу")
    mark = tx.get(ManualStatus, (account_id, number, sku, kind))
    if (mark and mark.version != version) or (not mark and (version or reset)):
        raise Conflict("Статус изменён или удалён. Обновите страницу")
    if reset:
        tx.delete(mark)
    elif mark:
        mark.label, mark.color, mark.version = label, color, uuid4()
    else:
        tx.add(
            ManualStatus(account_id=account_id, number=number, sku=sku, kind=kind, label=label, color=color)
        )
    tx.add(
        AuditEvent(
            actor_id=actor.id,
            kind="reconciliation_mark_removed" if reset else "reconciliation_mark_saved",
            details={"account_id": str(account_id), "posting_number": number, "sku": sku, "operation": kind},
        )
    )


def _save_page(tx, run, snapshots, *, returns):
    # An unsuccessful lookup must not erase a previously confirmed Ozon return.
    previous = {}
    if returns is None:
        delivered = [s.source_id for s in snapshots if s.state == "delivered"]
        if delivered:
            for number, products in tx.execute(
                select(Posting.number, Posting.products).where(
                    Posting.account_id == run.account_id, Posting.number.in_(delivered)
                )
            ):
                for product in products:
                    if product.get("ozon_returns"):
                        previous[number, product["sku"]] = product["ozon_returns"]
    rows = []
    for saved in snapshots:
        products = []
        for item in saved.items:
            refs = {r.kind: r.value for r in item.product_references}
            product = dict(
                sku=refs["sku"],
                article=refs.get("offer_id", ""),
                name=item.name or "",
                quantity=item.quantity,
            )
            if saved.state == "delivered":
                product["returns_checked"] = returns is not None
                statuses = (returns if returns is not None else previous).get((saved.source_id, refs["sku"]))
                if statuses:
                    product["ozon_returns"] = statuses
            products.append(product)
        day = saved.processing_started_at
        rows.append(
            dict(
                account_id=run.account_id,
                number=saved.source_id,
                state=saved.state,
                source_status=saved.source_status,
                observed_at=saved.observed_at,
                sent_on=day.astimezone(MSK).date() if day else None,
                products=products,
            )
        )
    if rows:
        stmt = upsert(Posting).values(rows)
        tx.execute(
            stmt.on_conflict_do_update(
                index_elements=[Posting.account_id, Posting.number],
                set_={
                    key: getattr(stmt.excluded, key)
                    for key in ("state", "source_status", "observed_at", "sent_on", "products")
                },
                where=Posting.observed_at <= stmt.excluded.observed_at,
            )
        )
