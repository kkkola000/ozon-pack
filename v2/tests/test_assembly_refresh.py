"""Operator refresh scope, independent scheduling and truthful completion receipts."""

from copy import deepcopy
from uuid import UUID

import pytest
from alembic import command
from sqlalchemy import select, text
from test_avito import flow as flow
from test_orders import execute, posting, saved_run
from test_orders import setup_orders as setup_orders
from test_yandex import pipeline as pipeline

from pack_v2.bootstrap.app import SCHEMA_REVISION
from pack_v2.cli import migration_config
from pack_v2.infrastructure.jobs import Queue
from pack_v2.modules.orders.models import OrderSync


@pytest.mark.parametrize(
    "market, fixture_name", [("ozon", "setup_orders"), ("yandex", "pipeline"), ("avito", "flow")]
)
def test_manual_refresh_requests_only_waiting_states(request, market, fixture_name, owner, db):
    fixture = request.getfixturevalue(fixture_name)
    if market == "ozon":
        orders, _, _, account, remote = fixture
    else:
        orders, remote, account = fixture[0].orders, fixture[2], fixture[3]
    remote.calls.clear()
    run_id = UUID(orders.packing_request_sync(owner, [account])["run_ids"][0])
    assert saved_run(db, run_id).mode == "assembly"
    orders.perform(Queue(db).claim())
    assert saved_run(db, run_id).status == "succeeded"
    if market == "ozon":
        calls = [body["filter"]["statuses"] for path, body, _ in remote.calls if path.endswith("/fbs/list")]
        assert calls and all(states == ["awaiting_deliver", "awaiting_packaging"] for states in calls)
    elif market == "yandex":
        calls = [body["statuses"] for _, path, body, _ in remote.calls if path.startswith("/v1/businesses/")]
        assert calls and all(states == ["PROCESSING"] for states in calls)
    else:
        calls = [
            params.get_list("statuses") for _, path, _, params in remote.calls if path.endswith("/orders")
        ]
        assert calls and all(
            states and set(states) <= {"on_confirmation", "on_assembly", "ready_to_ship"} for states in calls
        )


def test_manual_refresh_checks_disappeared_queue_but_skips_orders_already_in_delivery(
    setup_orders, owner, db
):
    orders, _, _, account, remote = setup_orders
    waiting = posting()
    delivery = posting("90000000-0002-1", status="delivering", substatus="delivering")
    remote.postings = [waiting, delivery]
    remote.details_by_number = {p["posting_number"]: deepcopy(p) for p in remote.postings}
    execute(orders, owner, account, db)
    remote.calls.clear()
    remote.postings = [delivery]
    remote.details_by_number[waiting["posting_number"]].update(status="cancelled", substatus="cancelled")
    result = orders.packing_request_sync(owner, [account])
    orders.perform(Queue(db).claim())
    assert saved_run(db, UUID(result["run_ids"][0])).status == "succeeded"
    requested = [body["posting_number"] for path, body, _ in remote.calls if path.endswith("/fbs/get")]
    assert requested == [waiting["posting_number"]]
    by_number = {row.posting_number: row for row in orders.list_shipments(owner).items}
    assert by_number[waiting["posting_number"]].state == "cancelled"
    assert by_number[delivery["posting_number"]].state == "in_delivery"


def test_background_and_manual_runs_coexist_and_exact_receipt_survives_new_run(setup_orders, owner, db):
    orders, _, connections, account, _ = setup_orders
    background = orders.request_sync(owner, account)[0]
    manual = UUID(orders.packing_request_sync(owner, [account])["run_ids"][0])
    assert background != manual
    assert orders.request_sync(owner, account) == [background]
    assert orders.packing_request_sync(owner, [account])["run_ids"] == [str(manual)]
    orders.perform(Queue(db).claim())
    orders.perform(Queue(db).claim())
    new_manual = UUID(orders.packing_request_sync(owner, [account])["run_ids"][0])
    assert new_manual != manual
    labels = {a.id: a for a in connections.account_labels(owner, section="pack")}
    with db.transaction() as tx:
        receipt = orders.packing_syncs(tx, labels, run_ids=[manual])
        assert [(r["id"], r["status"]) for r in receipt] == [(str(manual), "succeeded")]
        assert tx.scalar(select(OrderSync.mode).where(OrderSync.id == background)) == "full"


def test_refresh_migration_roundtrip_before_first_use(db, settings):
    command.downgrade(migration_config(settings), "0025_a4_printing")
    with db.transaction() as tx:
        assert tx.scalar(text("SELECT to_regclass('pack_v2.uq_order_syncs_assembly')")) is None
    command.upgrade(migration_config(settings), "head")
    with db.transaction() as tx:
        assert tx.scalar(text("SELECT to_regclass('pack_v2.uq_order_syncs_assembly')")) is not None


def test_refresh_history_blocks_lossy_schema_downgrade(setup_orders, owner, db, settings):
    orders, _, _, account, _ = setup_orders
    orders.packing_request_sync(owner, [account])
    with pytest.raises(RuntimeError, match="Assembly refresh history exists"):
        command.downgrade(migration_config(settings), "0025_a4_printing")
    with db.transaction() as tx:
        assert tx.scalar(text("SELECT version_num FROM pack_v2.alembic_version")) == SCHEMA_REVISION


def test_manual_refresh_does_not_bypass_background_retry_after(setup_orders, owner, db):
    orders, _, _, account, remote = setup_orders
    background = orders.request_sync(owner, account)[0]
    remote.fbs_mode = "rate"
    orders.perform(Queue(db).claim())
    assert saved_run(db, background).status == "retrying"
    calls = len(remote.calls)
    result = orders.packing_request_sync(owner, [account])
    assert result["run_ids"] == [] and result["errors"]
    assert len(remote.calls) == calls
    with db.transaction() as tx:
        assert not list(tx.scalars(select(OrderSync.id).where(OrderSync.mode == "assembly")))


def test_already_queued_manual_run_waits_for_background_cooldown(setup_orders, owner, db):
    orders, _, _, account, remote = setup_orders
    orders.request_sync(owner, account)
    manual = UUID(orders.packing_request_sync(owner, [account])["run_ids"][0])
    remote.fbs_mode = "rate"
    orders.perform(Queue(db).claim())
    calls = len(remote.calls)
    orders.perform(Queue(db).claim())
    assert saved_run(db, manual).status == "retrying"
    assert len(remote.calls) == calls


@pytest.mark.parametrize("market,fixture_name", [("yandex", "pipeline"), ("avito", "flow")])
def test_delivery_read_does_not_request_assembly_states(request, market, fixture_name, owner, db):
    from datetime import timedelta

    fixture = request.getfixturevalue(fixture_name)
    orders, remote, account = fixture[0].orders, fixture[2], fixture[3]
    remote.calls.clear()
    run_id = orders.delivery_sync._enqueue(account, None)
    orders.perform(Queue(db).claim())
    run = saved_run(db, run_id)
    assert run.status == "succeeded" and run.until - run.since == timedelta(days=1)
    if market == "yandex":
        payload = next(body for _, path, body, _ in remote.calls if path.startswith("/v1/businesses/"))
        assert payload["statuses"] == ["DELIVERY", "PICKUP"]
        assert payload["dates"] == {
            "updateDateFrom": run.since.isoformat(),
            "updateDateTo": run.until.isoformat(),
        }
    else:
        query = next(params for _, path, _, params in remote.calls if path.endswith("/orders"))
        assert query.get_list("statuses") == ["in_transit"]
        assert int(query["dateFrom"]) == int(run.since.timestamp())
