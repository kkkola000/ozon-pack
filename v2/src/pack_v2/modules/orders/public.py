import json
import re
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from uuid import UUID

from cryptography.fernet import InvalidToken
from sqlalchemy import select

from pack_v2.infrastructure.jobs import ClaimedJob
from pack_v2.integrations.public import AccountSync, ReadError, ReadPage
from pack_v2.modules.catalog.public import Catalog
from pack_v2.modules.identity.public import Principal
from pack_v2.shared.errors import Conflict, DomainError

from . import packing, queries, refresh
from . import repository as store
from .contracts import PackingObservation
from .models import OrderSync

STATES = {
    "all",
    "awaiting_assembly",
    "awaiting_dispatch",
    "in_delivery",
    "delivered",
    "cancelled",
    "unknown",
    "review",
    "split",
}


class Orders:
    @staticmethod
    def import_guard(tx):
        from .models import Shipment

        if tx.scalar(select(Shipment.id).limit(1)):
            raise Conflict("Перенос выполняется в отдельную базу v2 без существующих заказов")

    @staticmethod
    def diagnostic_target(tx, code, account_ids):
        from .models import ShipmentRef

        ids = set(
            tx.scalars(
                select(ShipmentRef.shipment_id).where(
                    ShipmentRef.value == code,
                    ShipmentRef.account_id.in_(account_ids),
                    ShipmentRef.kind.not_in(("campaign_id", "layout_digest", "wb_meta", "wb_b2b")),
                )
            )
        )
        if len(ids) != 1:
            raise Conflict("Отправление не найдено либо найдено в нескольких кабинетах. Укажите --account")
        return next(iter(ids))

    def avito_identity(self, account_id, posting_number):
        """Read port for the adapter; no ORM objects, buyer data or transactions escape."""
        from sqlalchemy.orm import aliased

        from .models import ShipmentRef

        posting, internal = aliased(ShipmentRef), aliased(ShipmentRef)
        with self.db.transaction() as tx:
            values = list(
                tx.scalars(
                    select(internal.value)
                    .join(
                        posting,
                        posting.shipment_id == internal.shipment_id,
                    )
                    .where(
                        posting.account_id == account_id,
                        internal.account_id == account_id,
                        posting.kind == "posting_number",
                        posting.value == posting_number,
                        posting.authoritative.is_(True),
                        internal.kind == "avito_order_id",
                        internal.authoritative.is_(True),
                    )
                )
            )
        if len(values) > 1:
            from pack_v2.shared.errors import Conflict

            raise Conflict("Не удалось однозначно определить заказ Авито")
        return values[0] if values else None

    @staticmethod
    def report_labels(tx, ids):
        from .models import ShipmentRef

        return dict(
            tx.execute(
                select(ShipmentRef.shipment_id, ShipmentRef.value).where(
                    ShipmentRef.shipment_id.in_(ids),
                    ShipmentRef.kind == "posting_number",
                    ShipmentRef.authoritative.is_(True),
                )
            ).all()
        )

    @staticmethod
    def visible_shipment_ids(account_id=None):
        from sqlalchemy import String

        from .models import Shipment

        statement = select(Shipment.id.cast(String))
        return statement.where(Shipment.account_id == account_id) if account_id else statement

    @staticmethod
    def report_matching_shipments(tx, query=None, account_id=None):
        from .models import Shipment, ShipmentRef

        statement = select(Shipment.id).join(ShipmentRef, ShipmentRef.shipment_id == Shipment.id)
        if account_id:
            statement = statement.where(Shipment.account_id == account_id)
        if query:
            statement = statement.where(
                ShipmentRef.value == query, ShipmentRef.kind.not_in(("campaign_id", "layout_digest"))
            )
        return set(tx.scalars(statement))

    @staticmethod
    def report_states(tx, ids):
        from .models import Shipment

        return dict(tx.execute(select(Shipment.id, Shipment.state).where(Shipment.id.in_(ids))).all())

    @staticmethod
    def return_link(
        tx, account_id, posting_number=None, external_order_id=None, order_number=None, *, wb_items=None
    ):
        from .models import OrderRef, Shipment, ShipmentRef

        if wb_items is not None:
            from .wildberries import return_link

            return return_link(tx, account_id, posting_number, order_number, wb_items)

        found = []
        shipment = None
        if posting_number:
            rows = list(
                tx.scalars(
                    select(Shipment)
                    .join(ShipmentRef, ShipmentRef.shipment_id == Shipment.id)
                    .where(
                        Shipment.account_id == account_id,
                        ShipmentRef.kind == "posting_number",
                        ShipmentRef.value == posting_number,
                        ShipmentRef.authoritative.is_(True),
                    )
                )
            )
            if len(rows) == 1:
                shipment = rows[0].id
                native = list(tx.scalars(select(OrderRef).where(OrderRef.order_id == rows[0].order_id)))
                for kind, value in (("order_id", external_order_id), ("order_number", order_number)):
                    known = {ref.value for ref in native if ref.kind == kind}
                    if value and known and value not in known:
                        return None, None
                found.append({rows[0].order_id})
            elif rows:
                return None, None
        for kind, value in (("order_id", external_order_id), ("order_number", order_number)):
            if value:
                ids = set(
                    tx.scalars(
                        select(OrderRef.order_id).where(
                            OrderRef.account_id == account_id, OrderRef.kind == kind, OrderRef.value == value
                        )
                    )
                )
                if ids:
                    found.append(ids)
        matches = set.intersection(*found) if found else set()
        return (next(iter(matches)), shipment) if len(matches) == 1 else (None, None)

    @staticmethod
    def return_label_barcodes(tx, account_ids, shipment_ids):
        """Only linked shipment labels, with Ozon's ii alias first."""
        from .models import ShipmentRef

        if not shipment_ids:
            return {}
        labels = {}
        for shipment_id, code in tx.execute(
            select(ShipmentRef.shipment_id, ShipmentRef.value)
            .where(
                ShipmentRef.account_id.in_(account_ids),
                ShipmentRef.shipment_id.in_(shipment_ids),
                ShipmentRef.kind == "label_barcode",
            )
            .order_by(ShipmentRef.value.ilike("ii%").desc(), ShipmentRef.value)
        ):
            labels.setdefault(shipment_id, code)
        return labels

    @staticmethod
    def is_shipment_sticker(tx, code, account_id):
        return bool(
            re.fullmatch(r"ii[0-9]+|WB-[0-9]+", code, re.IGNORECASE)
            or Orders.return_scan_targets(tx, code, [account_id])
        )

    @staticmethod
    def return_scan_targets(tx, code, account_ids):
        """Exact shipment sticker aliases for return receipt; no marketplace request."""
        from .models import Shipment, ShipmentRef

        return tx.execute(
            select(Shipment.account_id, Shipment.id, Shipment.order_id)
            .join(ShipmentRef, ShipmentRef.shipment_id == Shipment.id)
            .where(
                Shipment.account_id.in_(account_ids),
                ShipmentRef.value == code,
                ShipmentRef.kind.in_(("posting_number", "label_barcode", "tracking_number")),
            )
            .distinct()
        ).all()

    @staticmethod
    def return_order_lock(tx, account_id, order_id):
        from pack_v2.shared.errors import NotFound

        from .models import Order, Shipment

        row = tx.scalar(
            select(Order).where(Order.id == order_id, Order.account_id == account_id).with_for_update()
        )
        if not row:
            raise NotFound("Заказ возврата не найден")
        return list(tx.scalars(select(Shipment.id).where(Shipment.order_id == order_id)))

    def packing_board(self, tx, account_ids):
        """Complete assembly queue; the assembly module owns completion/lease policy."""
        from .models import Shipment

        rows = tx.scalars(
            select(Shipment)
            .where(*packing.queue_conditions(account_ids))
            .order_by(Shipment.deadline.asc().nulls_last(), Shipment.processing_started_at, Shipment.id)
        ).all()
        return queries.views(tx, rows, self.catalog)

    def packing_completed_shipments(self, tx, shipment_ids):
        from .models import Shipment

        rows = tx.scalars(
            select(Shipment).where(Shipment.id.in_(shipment_ids), Shipment.state != "split")
        ).all()
        return {row.id: row for row in queries.views(tx, rows, self.catalog)} if rows else {}

    @staticmethod
    def packing_queue_state(tx, account_ids):
        """IDs/revisions only: navigation must not load products, photos or scan codes."""
        from .models import Shipment

        return {
            sid: (aid, revision)
            for sid, aid, revision in tx.execute(
                select(Shipment.id, Shipment.account_id, Shipment.assembly_revision).where(
                    *packing.queue_conditions(account_ids)
                )
            )
        }

    @staticmethod
    def packing_unsplit_ids(tx, shipment_ids):
        from .models import Shipment

        return set(
            tx.scalars(select(Shipment.id).where(Shipment.id.in_(shipment_ids), Shipment.state != "split"))
        )

    @staticmethod
    def packing_revisions(tx, shipment_ids):
        from .models import Shipment

        return dict(
            tx.execute(
                select(Shipment.id, Shipment.assembly_revision).where(Shipment.id.in_(shipment_ids))
            ).all()
        )

    def packing_request_sync(self, actor, account_ids):
        """Assembly operators may request order reads, never change connection settings."""
        actor.require("pack")
        ids, errors = [], []
        for account_id in account_ids:
            try:
                actor.require_account(account_id)
                ids.append(str(self.packing_sync._enqueue(account_id, actor.id)))
            except DomainError as error:
                errors.append(str(error))
        return {"run_ids": ids, "errors": errors}

    @staticmethod
    def packing_syncs(tx, accounts, run_ids=None):
        from pack_v2.infrastructure.models import Job

        query = select(OrderSync).where(OrderSync.account_id.in_(accounts), OrderSync.mode == "assembly")
        if run_ids:
            query = query.where(OrderSync.id.in_(run_ids)).order_by(OrderSync.created_at, OrderSync.id)
        else:
            query = query.distinct(OrderSync.account_id).order_by(
                OrderSync.account_id, OrderSync.created_at.desc(), OrderSync.id.desc()
            )
        runs = list(tx.scalars(query))
        jobs = {j.id: j for j in tx.scalars(select(Job).where(Job.id.in_([r.job_id for r in runs])))}
        result, now = [], datetime.now(UTC)
        for run in runs:
            status, error, job = run.status, run.error, jobs[run.job_id]
            if run.credential_revision != accounts[run.account_id].credential_revision:
                status, error = "stale", "Ключи изменились. Обновите заказы"
            elif status in ("queued", "running", "retrying") and (
                job.status in ("failed", "succeeded")
                or job.status == "running"
                and job.lease_until <= now
                and job.attempts >= job.max_attempts
            ):
                status, error = "failed", "Загрузка прервана. Обновите заказы повторно"
            result.append(
                {
                    "id": str(run.id),
                    "account_id": str(run.account_id),
                    "status": status,
                    "error": error,
                    "pages": run.pages,
                    "items": run.items,
                }
            )
        return result

    def print_codes(self, tx, shipment_id, prefix="OZN"):
        from .models import ShipmentItem

        rows = list(
            tx.scalars(
                select(ShipmentItem)
                .where(ShipmentItem.shipment_id == shipment_id, ShipmentItem.source_present.is_(True))
                .order_by(ShipmentItem.source_line_id)
            )
        )
        codes = self.catalog.print_codes(tx, {r.offer_id for r in rows if r.offer_id}, prefix)
        result = []
        for row in rows:
            code = next(
                (r["value"] for r in row.references if r["kind"] == "wb_barcode"), codes.get(row.offer_id)
            )
            if code:
                if len(result) + row.quantity > 500:
                    raise DomainError("За один раз можно напечатать не больше 500 товарных штрихкодов")
                result.extend([code] * row.quantity)
        return result

    def print_unit_codes(self, tx, shipment_id, unit_ids, prefix="OZN"):
        from .models import OrderLine, OrderUnit, ShipmentItem, ShipmentUnit

        units = list(
            tx.execute(
                select(OrderUnit, OrderLine)
                .join(OrderLine, OrderLine.id == OrderUnit.line_id)
                .join(ShipmentUnit, ShipmentUnit.unit_id == OrderUnit.id)
                .where(
                    ShipmentUnit.shipment_id == shipment_id,
                    ShipmentUnit.released_at.is_(None),
                    OrderUnit.id.in_([UUID(v) for v in unit_ids]),
                )
            )
        )
        items = {
            "packing:" + r.source_line_id: r
            for r in tx.scalars(
                select(ShipmentItem).where(
                    ShipmentItem.shipment_id == shipment_id, ShipmentItem.source_present.is_(True)
                )
            )
        }
        offers = {
            items[line.external_line_id].offer_id for _, line in units if line.external_line_id in items
        }
        codes = self.catalog.print_codes(tx, offers, prefix)
        return [
            codes[item.offer_id]
            for _, line in units
            if (item := items.get(line.external_line_id)) and item.offer_id in codes
        ]

    def __init__(self, db, connections, catalog: Catalog, *, lookback_days=30):
        self.db, self.connections, self.catalog = db, connections, catalog
        connections.avito_resolver = self.avito_identity
        connections.wildberries_resolver = self.wildberries_shipments
        self.lookback_days = lookback_days
        self.on_observed = None
        options = dict(
            kind="orders.sync",
            dataset="shipments",
            section="orders",
            complete=self._complete,
            begin=self._begin,
            context_values=lambda run: {
                "since": run.since,
                "until": run.until,
                "mode": run.mode,
                "target": run.target_shipment_id,
                "expected_revision": run.expected_shipment_revision,
            },
        )
        self._sync_options = options
        self.sync = AccountSync(
            db,
            connections,
            OrderSync,
            **options,
            scope=lambda model: model.mode != "point",
        )

        def stream(mode):
            def scope(model):
                selected = model.mode == mode
                if mode == "full":
                    # The unique index also covers pre-upgrade working jobs. Once drained,
                    # their history must not delay the first daily run.
                    active = model.status.in_(("queued", "running", "retrying"))
                    selected = selected | ((model.mode == "working") & active)
                return selected

            return AccountSync(
                db,
                connections,
                OrderSync,
                **options,
                scope=scope,
                prepare_run=lambda tx, source, automatic, now: self._prepare_window(tx, source, now, mode),
            )

        self.background_sync = stream("full")
        self.packing_sync = stream("assembly")
        self.delivery_sync = stream("delivery")

    def wildberries_shipments(self, source, numbers):
        from .wildberries import saved_shipments

        with self.db.transaction() as tx:
            self.connections.lock_source(tx, source)
            return saved_shipments(tx, source, numbers)

    def _depth(self, mode):
        if mode in ("full", "recent"):
            return timedelta(days=7)
        if mode == "delivery":
            return timedelta(days=1)
        return timedelta(days=self.lookback_days)

    @staticmethod
    def _retry_until(tx, account_id, credential_revision, now):
        return tx.scalar(
            select(OrderSync.retry_at)
            .where(
                OrderSync.account_id == account_id,
                OrderSync.credential_revision == credential_revision,
                OrderSync.mode != "point",
                OrderSync.retry_at > now,
            )
            .order_by(OrderSync.retry_at.desc())
            .limit(1)
        )

    def _prepare_window(self, tx, source, now, mode):
        if self._retry_until(tx, source.account_id, source.credential_revision, now):
            raise DomainError("Площадка попросила повторить загрузку позже")
        return {"since": now - self._depth(mode), "until": now, "mode": mode}

    def _begin(self, tx, run):
        # A command may have waited for a stopped/busy worker. Read a current window.
        # Explicit calendar periods are durable and stay unchanged on retries.
        if run.mode != "period":
            run.until = run.started_at
            run.since = run.until - self._depth(run.mode)
        if run.mode != "point":
            retry_at = self._retry_until(tx, run.account_id, run.credential_revision, run.started_at)
            if retry_at:
                source = self.connections.source_at_revision(tx, run.account_id, run.credential_revision)
                raise ReadError(
                    "rate_limited",
                    retry_after=(retry_at - run.started_at).total_seconds(),
                    marketplace=source.marketplace,
                )
        if run.mode == "point":
            saved = packing.lock_shipment(tx, run.target_shipment_id)
            if saved.account_id != run.account_id:
                raise DomainError("Кабинет отправления не совпадает с заданием")
            run.expected_shipment_revision = saved.revision

    @staticmethod
    def _complete(tx, run):
        if run.mode == "point":
            target = packing.lock_shipment(tx, run.target_shipment_id)
            store.complete(tx, run, order_id=target.order_id)
        else:
            store.complete(tx, run)

    @staticmethod
    def label_target(tx, shipment_id):
        from . import documents

        return documents.target(tx, shipment_id)

    def archive_info(self, tx, shipment_ids):
        from . import documents

        return documents.archive_info(tx, shipment_ids, self.catalog)

    @staticmethod
    def archive_search(query):
        from . import documents

        return documents.archive_search(query)

    def packing_manifest(self, tx, shipment_id):
        return packing.manifest(tx, shipment_id, self.catalog)

    def packing_ready_manifest(self, tx, shipment_id):
        return packing.manifest(tx, shipment_id, self.catalog, allow_ship_failed=True)

    @staticmethod
    def packing_lock(tx, shipment_id):
        packing.lock_shipment(tx, shipment_id)

    @staticmethod
    def packing_plan(tx, manifest):
        return packing.plan_units(tx, manifest)

    @staticmethod
    def import_units(tx, manifest):
        return packing.plan_units(tx, manifest, historical=True)

    @staticmethod
    def packing_layout(tx, manifest, units, *, automatic=False):
        from . import layout

        return layout.groups(tx, manifest, units, automatic=automatic)

    @staticmethod
    def packing_save_layout(tx, manifest, units, groups):
        from . import layout

        return layout.save(tx, manifest, units, groups)

    def packing_confirm_split(self, tx, original_id, snapshots, mapping, source):
        from . import layout

        original = packing.lock_shipment(tx, original_id)
        return layout.confirm(tx, original, snapshots, mapping, self.catalog, source)

    @staticmethod
    def packing_numbers(tx, shipment_ids):
        from .models import ShipmentRef

        return dict(
            tx.execute(
                select(ShipmentRef.shipment_id, ShipmentRef.value).where(
                    ShipmentRef.shipment_id.in_(shipment_ids),
                    ShipmentRef.kind == "posting_number",
                    ShipmentRef.authoritative.is_(True),
                )
            ).all()
        )

    @staticmethod
    def packing_ids(tx, account_id, numbers):
        from .models import ShipmentRef

        return tuple(
            tx.scalars(
                select(ShipmentRef.shipment_id).where(
                    ShipmentRef.account_id == account_id,
                    ShipmentRef.kind == "posting_number",
                    ShipmentRef.value.in_(numbers),
                )
            )
        )

    @staticmethod
    def packing_split_current(tx, children):
        from .models import Shipment

        rows = {
            str(r.id): r
            for r in tx.scalars(
                select(Shipment).where(Shipment.id.in_([UUID(child["shipment_id"]) for child in children]))
            )
        }
        return bool(children) and all(
            (row := rows.get(child["shipment_id"]))
            and not row.needs_review
            and row.state == "awaiting_dispatch"
            and row.assembly_revision == child["source_revision"]
            for child in children
        )

    def packing_candidates(self, tx, **kwargs):
        return packing.candidates(tx, self.catalog, **kwargs)

    @staticmethod
    def packing_refresh(tx, source, shipment_id, actor_id=None):
        return packing.queue_refresh(tx, source, shipment_id, actor_id)

    @staticmethod
    def packing_refresh_status(tx, run_id, account_id, shipment_id):
        return packing.refresh_status(tx, run_id, account_id, shipment_id)

    @staticmethod
    def packing_observation_current(tx, observation):
        row = packing.lock_shipment(tx, observation.shipment_id)
        return row.revision == observation.shipment_revision

    @staticmethod
    def packing_label_matches(tx, shipment_id, code):
        from .models import ShipmentRef

        return (
            tx.scalar(
                select(ShipmentRef.value)
                .where(
                    ShipmentRef.shipment_id == shipment_id,
                    ShipmentRef.value == code,
                    ShipmentRef.kind.not_in(("campaign_id", "layout_digest", "wb_meta", "wb_b2b")),
                )
                .limit(1)
            )
            is not None
        )

    def packing_observe(self, tx, source, snapshot):
        """Persist a provider observation obtained under the caller's account/order fences."""
        from uuid import uuid4

        from pack_v2.infrastructure.jobs import enqueue
        from pack_v2.infrastructure.models import Job

        now = datetime.now(UTC)
        run = OrderSync(
            id=uuid4(),
            account_id=source.account_id,
            credential_revision=source.credential_revision,
            mode="working",
            since=now,
            until=now,
            status="succeeded",
            finished_at=now,
        )
        run.job_id = enqueue(tx, "orders.sync", "orders.observed:" + str(run.id), {"run_id": str(run.id)})
        tx.get(Job, run.job_id).status = "succeeded"
        tx.add(run)
        tx.flush()
        self._apply_page(tx, run, (snapshot,))
        tx.flush()

    def _save_delivery(self, tx, run, snapshots):
        from .models import Shipment, ShipmentRef

        by_number = {snapshot.source_id: snapshot for snapshot in snapshots if snapshot.delivery_details}
        stored = tx.execute(
            select(ShipmentRef.value, Shipment)
            .join(Shipment, Shipment.id == ShipmentRef.shipment_id)
            .where(
                ShipmentRef.account_id == run.account_id,
                ShipmentRef.kind == "posting_number",
                ShipmentRef.authoritative.is_(True),
                ShipmentRef.value.in_(by_number),
            )
        )
        for number, row in stored:
            snapshot = by_number[number]
            if row.observed_at == snapshot.observed_at:
                delivery = self._open_delivery(row)
                updated = {**delivery, **snapshot.delivery_details}
                if updated != delivery:
                    row.encrypted_delivery = self.connections.order_box.seal(json.dumps(updated).encode())

    def _open_delivery(self, row):
        if row.encrypted_delivery is None:
            return {}
        try:
            return json.loads(self.connections.order_box.open(row.encrypted_delivery))
        except (InvalidToken, ValueError):
            return {}

    def delivery(self, actor, shipment_id):
        from .models import Shipment

        actor.require("orders")
        with self.db.transaction(actor) as tx:
            row = tx.get(Shipment, shipment_id)
            return self._open_delivery(row) if row else {}

    def _apply_page(self, tx, run, snapshots):
        store.apply_page(tx, run, snapshots, self.catalog)
        tx.flush()
        if any(snapshot.delivery_details for snapshot in snapshots):
            self._save_delivery(tx, run, snapshots)
        if self.on_observed:
            for snapshot in snapshots:
                ids = self.packing_ids(tx, run.account_id, {snapshot.source_id})
                if len(ids) == 1:
                    from .models import Shipment

                    shipment_id = next(iter(ids))
                    current = tx.get(Shipment, shipment_id)
                    if (
                        current.observed_at == snapshot.observed_at
                        and current.source_status == snapshot.source_status
                    ):
                        self.on_observed(tx, shipment_id, snapshot)

    @staticmethod
    def packing_confirm_ready(tx, manifest, observed_at, substatus):
        """Persist an exact, fresh GET observation; assembly cannot invent a source status."""
        from pack_v2.infrastructure.models import AuditEvent

        row = packing.lock_shipment(tx, manifest.shipment_id)
        if (
            row.assembly_revision != manifest.assembly_revision
            or row.state not in packing.ELIGIBLE
            and not (
                row.source_substatus == "ship_failed"
                and row.source_status in ("awaiting_packaging", "awaiting_deliver")
            )
            or row.needs_review
        ):
            raise DomainError("Состояние отправления изменилось во время сборки")
        if row.observed_at and row.observed_at > observed_at:
            raise DomainError("Получено более новое состояние отправления. Повторите сверку")
        changed = (row.state, row.source_status, row.source_substatus) != (
            "awaiting_dispatch",
            "awaiting_deliver",
            substatus,
        )
        row.state, row.source_status, row.source_substatus = (
            "awaiting_dispatch",
            "awaiting_deliver",
            substatus,
        )
        row.transition_failed = False
        row.observed_at, row.checked_at = observed_at, datetime.now(UTC)
        if changed:
            from .models import Order

            tx.get(Order, row.order_id).revision += 1
            row.revision += 1
            tx.add(
                AuditEvent(
                    kind="shipment_readiness_observed",
                    subject_id=row.id,
                    details={
                        "account_id": str(row.account_id),
                        "state": row.state,
                        "observed_at": observed_at.isoformat(),
                    },
                )
            )

    def list_shipments(
        self, actor: Principal, *, account_id=None, query="", state="all", page=1, since=None, until=None
    ):
        actor.require("orders")
        if state not in STATES or not 1 <= page <= 10000 or len(query) > 512:
            raise DomainError("Проверьте фильтры заказов")
        if since and until and since > until:
            raise DomainError("Начало периода не может быть позже окончания")
        with self.db.transaction(actor) as tx:
            return queries.listing(
                tx,
                self.catalog,
                account_id=account_id,
                query=query.strip(),
                state=state,
                page=page,
                since=since,
                until=until,
            )

    def shipment_counts(self, actor: Principal, *, account_id=None, query="", since=None, until=None):
        actor.require("orders")
        if len(query) > 512 or since and until and since > until:
            raise DomainError("Проверьте фильтры заказов")
        with self.db.transaction(actor) as tx:
            return queries.counts(
                tx, self.catalog, account_id=account_id, query=query.strip(), since=since, until=until
            )

    def shipment(self, actor: Principal, shipment_id: UUID):
        actor.require("orders")
        with self.db.transaction(actor) as tx:
            return queries.detail(tx, self.catalog, shipment_id)

    def sync_status(self, actor):
        return self.sync.sync_status(actor)

    def refresh_status(self, actor, run_ids):
        views = self.sync.sync_status(actor, run_ids=run_ids)
        with self.db.transaction(actor) as tx:
            windows = {
                run.id: {"since": run.since, "until": run.until, "mode": run.mode}
                for run in tx.scalars(select(OrderSync).where(OrderSync.id.in_([view.id for view in views])))
            }
        return [{**asdict(view), **windows[view.id]} for view in views]

    def request_sync(self, actor, account_id=None):
        return self.background_sync.request_sync(actor, account_id, section_access=True)

    def request_refresh(self, actor, account_id=None, *, since=None, until=None):
        actor.require("orders")
        period = refresh.window(since, until)

        def prepare(tx, source, automatic, now):
            values = self._prepare_window(tx, source, now, "period" if period else "recent")
            values["since"], values["until"] = period or (now - timedelta(days=7), now)
            return values

        coordinator = AccountSync(
            self.db,
            self.connections,
            OrderSync,
            **self._sync_options,
            scope=lambda model: model.mode.in_(refresh.MODES),
            prepare_run=prepare,
            validate_reuse=lambda run: refresh.validate_reuse(run, period),
        )
        return coordinator.request_sync(actor, account_id, section_access=True, strict=True)

    def schedule(self, minutes):
        if minutes <= 0:
            return
        self.packing_sync.schedule(minutes)
        self.delivery_sync.schedule(minutes)
        self.background_sync.schedule(24 * 60)

    def perform(self, job: ClaimedJob):
        return self.sync.perform(job, self._read)

    def _read(self, context, reader):
        config = context.values
        if config["mode"] == "point":
            target = context.write(lambda tx, run: self.packing_manifest(tx, run.target_shipment_id))
            try:
                snapshot = reader.get_shipment(target.posting_number)
            except ReadError as error:
                raise error.at("shipment.read") from None

            def apply(tx, run):
                saved = packing.lock_shipment(tx, run.target_shipment_id)
                if saved.revision != config["expected_revision"]:
                    raise ReadError(
                        "incomplete", marketplace=context.source.marketplace, reason="local_changed"
                    )
                if snapshot is None:
                    store.missing(tx, run, saved.id)
                else:
                    if snapshot.source != context.source:
                        raise ReadError(
                            "invalid_response",
                            marketplace=context.source.marketplace,
                            reason="source_mismatch",
                        )
                    if snapshot.source_id != target.posting_number:
                        raise ReadError(
                            "invalid_response",
                            marketplace=context.source.marketplace,
                            reason="posting_mismatch",
                        )
                    self._apply_page(tx, run, (snapshot,))
                    run.items = 1
                run.pages = 1
                if snapshot is not None:
                    tx.flush()
                    return PackingObservation(run.id, saved.id, saved.revision, snapshot)

            observation = context.write(apply)
            if snapshot is None:
                raise ReadError(
                    "not_found",
                    status=404,
                    marketplace=context.source.marketplace,
                    operation="/v3/posting/fbs/get" if context.source.marketplace == "ozon" else None,
                )
            return observation
        # A pre-upgrade working job may still be queued. Keep it scoped to the waiting list.
        mode = config["mode"]
        if context.source.marketplace == "yandex" and mode != "delivery" and hasattr(reader, "warehouses"):
            from .models import MarketWarehouse

            fresh = context.write(
                lambda tx, run: tx.scalar(
                    select(MarketWarehouse.warehouse_id)
                    .where(
                        MarketWarehouse.account_id == run.account_id,
                        MarketWarehouse.refreshed_at > datetime.now(UTC) - timedelta(hours=12),
                    )
                    .limit(1)
                )
            )
            if not fresh:
                try:
                    directory = reader.warehouses()
                except ReadError:
                    # A token without warehouse permissions can still read orders.
                    directory = {}
                if directory:
                    context.write(lambda tx, run: store.refresh_warehouses(tx, run, directory))
        states = {
            "assembly": ("awaiting_assembly", "awaiting_dispatch"),
            "working": ("awaiting_assembly", "awaiting_dispatch"),
            "delivery": ("in_delivery",),
        }.get(mode)
        windows = (
            refresh.chunks(config["since"], config["until"])
            if config["mode"] == "period"
            else ((config["since"], config["until"]),)
        )
        for since, until in windows:
            final = False
            for page in reader.iter_shipments(since, until, states=states):
                if final:
                    raise ReadError("invalid_response")
                context.page(page, self._apply_page)
                final = page.is_last
            if not final:
                raise ReadError("incomplete")
        after = None
        while True:
            pending = context.write(
                lambda tx, run, after=after: store.candidates(
                    tx,
                    run.account_id,
                    run.id,
                    after,
                    states=states,
                    period=None if mode in ("assembly", "working") else (run.since, run.until),
                )
            )
            if not pending:
                break
            if context.source.marketplace == "wildberries":
                snapshots = reader.get_shipments(number for _, number in pending)
                context.page(
                    ReadPage(context.source, "shipments", tuple(snapshots.values()), None, True),
                    self._apply_page,
                )
                missing = [sid for sid, number in pending if number not in snapshots]
                if missing:

                    def mark_missing(tx, run, missing=missing):
                        for sid in missing:
                            store.missing(tx, run, sid)

                    context.write(mark_missing)
                after = pending[-1][0]
                continue
            for shipment_id, number in pending:
                snapshot = reader.get_shipment(number)
                if snapshot is None:
                    context.write(
                        lambda tx, run, shipment_id=shipment_id: store.missing(tx, run, shipment_id)
                    )
                else:
                    if snapshot.source_id != number:
                        raise ReadError("invalid_response")
                    context.page(
                        ReadPage(context.source, "shipments", (snapshot,), None, True),
                        self._apply_page,
                    )
            after = pending[-1][0]
        after = None
        while True:
            after = context.write(
                lambda tx, run, after=after: store.relink_batch(
                    tx, run, self.catalog, after, changes_packing=context.source.marketplace != "wildberries"
                )
            )
            if after is None:
                break


__all__ = ["Orders", "PackingObservation"]
