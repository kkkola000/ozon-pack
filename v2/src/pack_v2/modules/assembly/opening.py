"""Continue a successful point refresh without waiting for a browser round trip.

Both durable jobs keep their own leases and retry rules. A process restart loses
only the in-memory optimization: normal discovery still obtains fresh evidence.
"""

import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from pack_v2.infrastructure.jobs import Queue
from pack_v2.modules.orders.public import PackingObservation
from pack_v2.shared.errors import DomainError

from .models import AssemblySession


def advance(service, observation):
    if not isinstance(observation, PackingObservation):
        return False
    try:
        with service.db.transaction() as tx:
            source = observation.snapshot.source
            service.connections.source_at_revision(tx, source.account_id, source.credential_revision)
            if not service.orders.packing_observation_current(tx, observation):
                return False
            row = tx.scalar(
                select(AssemblySession)
                .where(
                    AssemblySession.refresh_run_id == observation.run_id,
                    AssemblySession.shipment_id == observation.shipment_id,
                    AssemblySession.status == "opening",
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if (
                row is None
                or row.account_id != source.account_id
                or row.credential_revision != source.credential_revision
                or row.lease_until <= datetime.now(UTC)
            ):
                return False
            status, _ = service.orders.packing_refresh_status(
                tx, row.refresh_run_id, row.account_id, row.shipment_id
            )
            manifest = service.orders.packing_manifest(tx, row.shipment_id)
            if (
                status != "succeeded"
                or not manifest.eligible
                or row.basis
                and (row.basis != manifest.basis or row.source_revision != manifest.assembly_revision)
            ):
                return False
            job_id = service.instances.opening_job(tx, row, manifest)
        if job_id is None:
            return False
        queue = Queue(service.db)
        job = queue.claim(lease_seconds=120, job_id=job_id)
        if job is None:
            return False  # Another worker owns it, or Retry-After has not elapsed.
        with queue.keep_alive(job):
            service.instances.perform(job, observation=observation)
        return True
    except (DomainError, SQLAlchemyError) as error:
        # The browser can resume the usual fenced activation/discovery path.
        logging.warning("assembly opening continuation delayed; type=%s", type(error).__name__)
        return False
