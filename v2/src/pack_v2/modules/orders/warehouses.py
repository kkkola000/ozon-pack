"""Independent warehouse directory refresh, one job per enabled seller account."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select

from pack_v2.infrastructure.error_events import record_error
from pack_v2.infrastructure.jobs import Queue, enqueue
from pack_v2.infrastructure.models import Job
from pack_v2.integrations.public import ReadError
from pack_v2.shared.errors import DomainError

from .repository import refresh_warehouses

MARKETS = {"ozon", "wildberries", "yandex"}
KIND = "warehouses.sync"


class WarehouseDirectory:
    def __init__(self, db, connections):
        self.db = db
        self.connections = connections

    def schedule(self, minutes=720):
        cutoff = datetime.now(UTC) - timedelta(minutes=minutes)
        for source in self.connections.sync_accounts():
            if source.marketplace not in MARKETS:
                continue
            account = str(source.account_id)
            with self.db.transaction() as tx:
                previous = tx.scalar(
                    select(Job)
                    .where(Job.kind == KIND, Job.payload["account"].astext == account)
                    .order_by(Job.created_at.desc())
                    .limit(1)
                )
                if previous and (
                    previous.status in ("pending", "running")
                    or (
                        previous.created_at > cutoff
                        and previous.payload["revision"] == source.credential_revision
                    )
                ):
                    continue
                enqueue(
                    tx,
                    KIND,
                    f"{KIND}:{account}:{previous.id if previous else 'first'}",
                    {"account": account, "revision": source.credential_revision},
                )

    def manual(self, actor, account_id):
        actor.require("settings")
        actor.require_account(account_id)
        with self.db.transaction(actor) as tx:
            source = self.connections.source_for_sync(tx, account_id)
        self._refresh(source)

    def _refresh(self, source, job=None):
        if source.marketplace not in MARKETS:
            raise DomainError("Площадка не предоставляет справочник складов")
        try:
            with self.connections.reader_for_sync(source) as reader:
                directory = reader.warehouses()
        except ReadError as exc:
            record_error(
                self.db,
                "worker_error",
                {"kind": KIND, "type": exc.kind, "status": exc.status},
                subject_id=source.account_id,
            )
            raise
        with self.db.transaction() as tx:
            self.connections.lock_source(tx, source)
            if job:
                Queue.finish_in(tx, job)
            refresh_warehouses(tx, source, directory)

    def perform(self, job):
        try:
            with self.db.transaction() as tx:
                source = self.connections.source_at_revision(
                    tx, UUID(job.payload["account"]), job.payload["revision"]
                )
            self._refresh(source, job)
        except ReadError as exc:
            with self.db.transaction() as tx:
                Queue.finish_in(
                    tx,
                    job,
                    failed=True,
                    retry=exc.retryable,
                    retry_at=datetime.now(UTC) + timedelta(seconds=max(60, exc.retry_after or 0)),
                )
        except DomainError:
            Queue(self.db).finish(job, failed=True)
