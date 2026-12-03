from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from test_instance_data import pipeline as pipeline
from test_readiness import all_scans
from test_readiness import ready_pipeline as ready_pipeline

from pack_v2.integrations.ozon.normalize import shipment
from pack_v2.integrations.reading import AccountSource
from pack_v2.modules.marking.models import MarkingAssignment


@pytest.mark.parametrize(
    "after_ship,delivered,release",
    [(False, None, True), (True, None, False), (None, None, False), (False, "2026-12-01T10:00:00Z", False)],
)
def test_only_proven_cancellation_before_delivery_releases_code(
    ready_pipeline, owner, db, after_ship, delivered, release
):
    view = all_scans(ready_pipeline, owner)
    assembly, _, remote, account = ready_pipeline
    raw = deepcopy(remote.details_by_number[view["posting_number"]])
    raw.update(
        status="cancelled",
        substatus="cancelled",
        cancellation={"cancelled_after_ship": after_ship},
        delivering_date=delivered,
    )
    source = AccountSource(account, "ozon", 1)
    snapshot = shipment(source, raw, datetime.now(UTC) + timedelta(seconds=1))
    with db.transaction() as tx:
        assembly.orders.packing_observe(tx, source, snapshot)
    with db.transaction() as tx:
        row = tx.scalar(select(MarkingAssignment))
        assert bool(row.released_at) is release
        assert row.release_reason == ("cancelled_before_delivery" if release else None)


def test_old_cancellation_snapshot_cannot_release_newer_assignment_evidence(ready_pipeline, owner, db):
    view = all_scans(ready_pipeline, owner)
    assembly, _, remote, account = ready_pipeline
    raw = deepcopy(remote.details_by_number[view["posting_number"]])
    raw.update(status="cancelled", substatus="cancelled", cancellation={"cancelled_after_ship": True})
    source, now = AccountSource(account, "ozon", 1), datetime.now(UTC)
    newer = shipment(source, raw, now + timedelta(seconds=2))
    raw["cancellation"]["cancelled_after_ship"] = False
    older = shipment(source, raw, now + timedelta(seconds=1))
    for observation in (newer, older):
        with db.transaction() as tx:
            assembly.orders.packing_observe(tx, source, observation)
    with db.transaction() as tx:
        assert tx.scalar(select(MarkingAssignment)).released_at is None
