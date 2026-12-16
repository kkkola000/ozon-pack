"""Manual date windows reach real adapters without changing scheduled reconciliation."""

from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from alembic import command
from avito_remote import AvitoRemote
from conftest import login
from sqlalchemy import select, text
from test_avito import CREDS, source
from test_avito import flow as flow
from test_orders import execute, posting, saved_run
from test_orders import setup_orders as setup_orders
from test_yandex import pipeline as pipeline

from pack_v2.bootstrap.app import SCHEMA_REVISION
from pack_v2.cli import migration_config
from pack_v2.infrastructure.jobs import Queue
from pack_v2.infrastructure.models import Job
from pack_v2.modules.orders.models import OrderSync
from pack_v2.shared.errors import Conflict, DomainError


@pytest.mark.parametrize(
    "market,fixture", [("ozon", "setup_orders"), ("yandex", "pipeline"), ("avito", "flow")]
)
@pytest.mark.parametrize("historical", [False, True])
def test_refresh_period_reaches_each_marketplace(request, owner, db, market, fixture, historical):
    data = request.getfixturevalue(fixture)
    orders, account, remote = (
        (data[0], data[3], data[4]) if market == "ozon" else (data[0].orders, data[3], data[2])
    )
    remote.calls.clear()
    filters = {"since": date(2026, 11, 1), "until": date(2026, 11, 2)} if historical else {}
    run_id = orders.request_refresh(owner, account, **filters)[0]
    assert orders.request_refresh(owner, account, **filters) == [run_id]
    orders.perform(Queue(db).claim())
    run = saved_run(db, run_id)
    assert run.status == "succeeded"
    if historical:
        assert run.mode == "period"
        assert run.since == datetime(2026, 10, 31, 21, tzinfo=UTC)
        assert run.until == datetime(2026, 11, 2, 20, 59, 59, 999999, tzinfo=UTC)
    else:
        assert run.mode == "recent" and run.until - run.since == timedelta(days=7)
        assert run.until == run.started_at
    if market == "ozon":
        body = next(body for path, body, _ in remote.calls if path.endswith("/fbs/list"))
        assert datetime.fromisoformat(body["filter"]["since"]) == run.since.replace(
            microsecond=run.since.microsecond // 1000 * 1000
        )
        assert datetime.fromisoformat(body["filter"]["to"]) == run.until.replace(
            microsecond=run.until.microsecond // 1000 * 1000
        )
        assert "statuses" not in body["filter"]
    elif market == "yandex":
        body = next(body for _, path, body, _ in remote.calls if path == "/v1/businesses/123/orders")
        assert datetime.fromisoformat(body["dates"]["updateDateFrom"]) == run.since
        assert datetime.fromisoformat(body["dates"]["updateDateTo"]) == run.until
        assert "statuses" not in body
    else:
        params = next(params for _, path, _, params in remote.calls if path.endswith("/orders"))
        assert int(params["dateFrom"]) == int(run.since.timestamp())
        assert not params.get_list("statuses")


@pytest.mark.parametrize("endpoint", ["form", "api"])
def test_refresh_button_and_json_forward_selected_days(setup_orders, client, owner, db, endpoint):
    orders, _, _, account, _ = setup_orders
    client.app.state.orders = orders
    login(client)
    csrf = client.get("/api/v2/me").json()["csrf"]
    data = {"account_id": str(account), "since": "2026-11-01", "until": "2026-11-02"}
    if endpoint == "form":
        response = client.post("/orders/sync", data={**data, "csrf": csrf, "state": "delivered"})
        assert response.status_code == 303 and "state=delivered" in response.headers["location"]
        assert "since=2026-11-01" in response.headers["location"]
    else:
        response = client.post("/api/v2/orders/sync", json=data, headers={"x-csrf-token": csrf})
        assert response.status_code == 202
    with db.transaction() as tx:
        run = tx.scalar(select(OrderSync))
        assert run.mode == "period" and run.since == datetime(2026, 10, 31, 21, tzinfo=UTC)
    assert (
        client.post(
            "/api/v2/orders/sync",
            json={**data, "since": "2026-11-03"},
            headers={"x-csrf-token": csrf},
        ).status_code
        == 400
    )


def test_changed_period_is_not_silently_reused_and_background_schedule_stays_independent(
    setup_orders, owner, db
):
    orders, _, _, account, _ = setup_orders
    first = orders.request_refresh(owner, account, since=date(2026, 11, 1), until=date(2026, 11, 2))[0]
    with pytest.raises(Conflict, match="другой период"):
        orders.request_refresh(owner, account)
    with pytest.raises(Conflict, match="другой период"):
        orders.request_refresh(owner)
    orders.schedule(5)
    with db.transaction() as tx:
        assert set(tx.scalars(select(OrderSync.mode))) == {"period", "full", "assembly", "delivery"}
    orders.perform(Queue(db).claim())
    assert saved_run(db, first).mode == "period"
    assert orders.sync_status(owner)[0].account_id == account


def test_manual_week_skips_old_unseen_orders_without_deleting_them(setup_orders, owner, db):
    orders, _, _, account, remote = setup_orders
    now = datetime.now(UTC)
    old = posting(in_process_at=(now - timedelta(days=60)).isoformat())
    recent = posting("recent-1", order_id=90001, order_number="recent", in_process_at=now.isoformat())
    remote.postings = [old, recent]
    remote.details_by_number = {r["posting_number"]: deepcopy(r) for r in remote.postings}
    execute(orders, owner, account, db)
    remote.postings = []
    remote.calls.clear()
    run_id = orders.request_refresh(owner, account)[0]
    orders.perform(Queue(db).claim())
    assert saved_run(db, run_id).status == "succeeded"
    reads = [body["posting_number"] for path, body, _ in remote.calls if path.endswith("/fbs/get")]
    assert reads == ["recent-1"]
    assert orders.list_shipments(owner).total == 2


def test_historical_window_survives_retry_and_is_read_in_bounded_chunks(setup_orders, owner, db):
    orders, _, _, account, remote = setup_orders
    remote.postings = []
    run_id = orders.request_refresh(owner, account, since=date(2026, 8, 1), until=date(2026, 11, 1))[0]
    before = saved_run(db, run_id)
    remote.fbs_mode = "rate"
    orders.perform(Queue(db).claim())
    assert saved_run(db, run_id).status == "retrying"
    with pytest.raises(DomainError, match="позже"):
        orders.request_sync(owner, account)
    with db.transaction() as tx:
        tx.get(Job, before.job_id).available_at = datetime.now(UTC) - timedelta(seconds=1)
        tx.get(OrderSync, run_id).retry_at = datetime.now(UTC) - timedelta(seconds=1)
    remote.fbs_mode = "ok"
    remote.calls.clear()
    orders.perform(Queue(db).claim())
    after = saved_run(db, run_id)
    assert after.status == "succeeded" and (after.since, after.until) == (before.since, before.until)
    windows = [
        (datetime.fromisoformat(body["filter"]["since"]), datetime.fromisoformat(body["filter"]["to"]))
        for path, body, _ in remote.calls
        if path.endswith("/fbs/list")
    ]
    assert len(windows) == 4 and windows[0][0] == before.since
    assert windows[-1][1] == before.until.replace(microsecond=999000)
    assert all(end - start <= timedelta(days=30) for start, end in windows)
    assert all(left[1] == right[0] for left, right in zip(windows, windows[1:], strict=False))


def test_refresh_history_blocks_lossy_downgrade(setup_orders, owner, db, settings):
    orders, _, _, account, _ = setup_orders
    orders.request_refresh(owner, account)
    with pytest.raises(RuntimeError, match="Manual refresh history exists"):
        command.downgrade(migration_config(settings), "0027_bulk_preparation")
    with db.transaction() as tx:
        assert tx.scalar(text("SELECT version_num FROM pack_v2.alembic_version")) == SCHEMA_REVISION


def test_avito_enforces_upper_date_even_when_list_api_only_accepts_date_from():
    remote = AvitoRemote()
    with remote.reader(source(), CREDS) as reader:
        pages = list(
            reader.iter_shipments(
                datetime(2024, 1, 1, tzinfo=UTC), datetime(2024, 12, 31, tzinfo=UTC), states=None
            )
        )
    assert pages[-1].is_last and not any(page.items for page in pages)


def test_refresh_status_tracks_returned_ids_instead_of_a_newer_background_run(
    setup_orders, client, owner, db
):
    orders, _, _, account, remote = setup_orders
    client.app.state.orders = orders
    login(client)
    run_id = orders.request_refresh(owner, account, since=date(2026, 11, 1), until=date(2026, 11, 2))[0]
    orders.schedule(5)
    assert client.get("/api/v2/orders/sync").json()[0]["id"] != str(run_id)
    rows = client.get("/api/v2/orders/sync", params={"ids": str(run_id)}).json()
    assert len(rows) == 1 and rows[0]["id"] == str(run_id) and rows[0]["mode"] == "period"
    assert datetime.fromisoformat(rows[0]["since"]) == datetime(2026, 10, 31, 21, tzinfo=UTC)
    assert client.get("/api/v2/orders/sync", params={"ids": str(uuid4())}).json() == []
    assert client.get("/api/v2/orders/sync", params=[("ids", str(uuid4()))] * 101).status_code == 422
    assert not remote.calls
