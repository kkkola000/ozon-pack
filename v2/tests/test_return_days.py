"""Selected-day return reads, document counters and settings access."""

import json
import re
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from conftest import PASSWORD, login
from playwright.sync_api import expect
from pydantic import SecretStr
from sqlalchemy import select, text
from test_instance_data import pipeline as pipeline
from test_operations import operations as operations
from test_operations import sync_returns
from test_operations_browser import page as page
from test_readiness import ready_pipeline as ready_pipeline
from test_yandex import CREDS, SOURCE

from pack_v2.bootstrap.app import SCHEMA_REVISION
from pack_v2.cli import migration_config, worker
from pack_v2.infrastructure.jobs import Queue
from pack_v2.infrastructure.models import Job
from pack_v2.integrations.reading import ReadError
from pack_v2.integrations.yandex.reader import YandexReadAdapter
from pack_v2.modules.returns.models import ReturnRecord, ReturnSync


def saved(db, run_id):
    with db.transaction() as tx:
        return tx.get(ReturnSync, UUID(str(run_id)))


def test_selected_day_reaches_ozon_and_stays_fixed_on_retry(operations, owner, db, monkeypatch):
    service, _, flow = operations
    sync_returns(operations, owner)
    account, remote = flow[3], flow[2]
    remote.calls.clear()
    original_handler, filters = remote.handle, []

    def observe(request):
        if request.url.path == "/v1/returns/list":
            filters.append(json.loads(request.content)["filter"])
        return original_handler(request)

    monkeypatch.setattr(remote, "handle", observe)
    requested = service.request_sync(owner, account, day=date(2026, 11, 28))
    run_id = requested["run_ids"][0]
    assert service.request_sync(owner, account, day=date(2026, 11, 28))["run_ids"] == [run_id]
    assert service.request_sync(owner, account, day=date(2026, 11, 29))["errors"]
    original = service._store

    def rate_limit(*args):
        raise ReadError("rate_limited", retry_after=60)

    monkeypatch.setattr(service, "_store", rate_limit)
    job = Queue(db).claim(120)
    assert job.kind == "returns.sync_day"
    service.perform(job)
    assert saved(db, run_id).day == date(2026, 11, 28)
    assert saved(db, run_id).status == "retrying"
    assert service.request_sync(owner, account)["errors"]
    with db.transaction() as tx:
        tx.get(Job, job.id).available_at = datetime.now(UTC) - timedelta(seconds=1)
        tx.get(ReturnSync, UUID(run_id)).retry_at = datetime.now(UTC) - timedelta(seconds=1)
    monkeypatch.setattr(service, "_store", original)
    service.perform(Queue(db).claim(120))
    assert saved(db, run_id).status == "succeeded"
    assert {"visual_status_name": "ArrivedAtReturnPlace"} in filters
    window = next(f["visual_status_change_moment"] for f in filters if "visual_status_change_moment" in f)
    assert datetime.fromisoformat(window["time_from"]) == datetime(2026, 11, 27, 21, tzinfo=UTC)
    assert datetime.fromisoformat(window["time_to"]) == datetime(2026, 11, 28, 20, 59, 59, 999999, tzinfo=UTC)


@pytest.mark.parametrize("stream", ["all", "received", "pickup"])
def test_yandex_return_day_uses_the_same_local_date_for_both_bounds(stream):
    from datetime import time
    from zoneinfo import ZoneInfo

    queries = []

    def handle(request):
        if request.url.path == "/v2/campaigns":
            return httpx.Response(200, json={"campaigns": [{"id": 777, "business": {"id": 123}}]})
        assert request.url.path == "/v2/campaigns/777/returns"
        queries.append(request.url.params)
        return httpx.Response(200, json={"status": "OK", "result": {"returns": []}})

    with YandexReadAdapter(SOURCE, CREDS, transport=httpx.MockTransport(handle)) as reader:
        list(
            reader.iter_returns(
                datetime.combine(date(2026, 11, 28), time.min, ZoneInfo("Europe/Moscow")),
                datetime.combine(date(2026, 11, 28), time.max, ZoneInfo("Europe/Moscow")),
                stream=stream,
            )
        )
    if stream == "pickup":
        assert len(queries) == 1 and queries[0].get("shipmentStatuses") == "READY_FOR_PICKUP"
        assert "fromDate" not in queries[0]
        return
    if stream == "received":
        assert len(queries) == 1 and queries[0].get("shipmentStatuses") == "PICKED"
    assert any(query.get("fromDate") == query.get("toDate") == "2026-11-28" for query in queries)


def test_acceptance_counter_counts_documents_and_does_not_double_after_creation(operations, owner, db):
    service = operations[0]
    row = sync_returns(operations, owner)[0]
    with db.transaction() as tx:
        template = tx.get(ReturnRecord, UUID(row["id"]))
        for n in range(500):
            tx.add(
                ReturnRecord(
                    account_id=template.account_id,
                    external_id=f"bulk-{n}",
                    posting_number=f"bulk-posting-{n}",
                    state="received",
                    source_status="ReceivedBySeller",
                    status_label="Получен",
                    items=template.items,
                    barcodes=[f"bulk-return-{n}"],
                    received_at=template.received_at,
                    observed_at=template.observed_at,
                    last_run_id=template.last_run_id,
                )
            )
    before = service.daily_preview(owner, date(2026, 11, 28))
    assert before["count"] == 501 and before["acts"] == before["counters"]["acceptance"] == 2
    result = service.create_daily(owner, uuid4(), date(2026, 11, 28))
    assert len(result["act_ids"]) == 2
    after = service.daily_preview(owner, date(2026, 11, 28))
    assert after["acts"] == after["count"] == 0 and after["counters"]["acceptance"] == 2
    assert service.daily_preview(owner, date(2026, 11, 29))["counters"]["acceptance"] == 2


def test_settings_move_and_save_without_returns_section(operations, owner, client, identity):
    login(client)
    assert "data-return-policy" not in client.get("/returns").text
    identity.create_user(owner, "settings-admin", PASSWORD, "admin", frozenset({"orders"}))
    client.cookies.clear()
    login(client, "settings-admin")
    assert client.get("/returns").status_code == 403
    response = client.get("/settings?tab=returns")
    assert response.status_code == 200 and "data-return-policy" in response.text
    csrf = client.get("/api/v2/me").json()["csrf"]
    result = client.post(
        "/api/v2/returns/settings",
        headers={"x-csrf-token": csrf},
        json={
            "revision": 0,
            "received_days": 14,
            "pickup_statuses": ["ArrivedAtReturnPlace"],
            "received_statuses": ["ReceivedBySeller"],
        },
    )
    assert result.status_code == 200 and result.json()["received_days"] == 14


@pytest.mark.parametrize("tab", ["pickup", "acceptance"])
def test_refresh_button_sends_only_active_return_stream(operations, owner, db, page, tab):
    sync_returns(operations, owner)
    browser, _ = page
    browser.goto(f"http://testserver/returns?tab={tab}")
    field = browser.locator("[data-return-day]")
    if tab == "acceptance":
        field.fill("2026-11-28")
        expect(browser).to_have_url(re.compile("day=2026-11-28"))
    else:
        expect(field).to_be_hidden()
    with browser.expect_request(
        lambda request: request.method == "POST" and request.url.endswith("/api/v2/returns/sync")
    ) as sent:
        browser.get_by_role("button", name="Обновить возвраты", exact=True).click()
    pickup = tab == "pickup"
    stream = "pickup" if pickup else "received"
    assert sent.value.post_data_json == {
        "account_id": None,
        "day": None if pickup else "2026-11-28",
        "stream": stream,
    }
    expect(browser.locator("[data-returns-message]")).to_contain_text("к выдаче" if pickup else "28.11.2026")
    with db.transaction() as tx:
        run = tx.scalar(select(ReturnSync).where(ReturnSync.stream == stream))
        assert run is not None and run.day == (None if pickup else date(2026, 11, 28))


def test_settings_form_saves_without_reloading(operations, owner, page):
    browser, _ = page
    browser.goto("http://testserver/settings?tab=returns")
    browser.locator('[name="received_days"]').fill("14")
    browser.get_by_role("button", name="Сохранить", exact=True).click()
    expect(browser.locator("[data-return-policy-message]")).to_have_text("Настройки сохранены")
    assert operations[0].settings(owner)["received_days"] == 14


def test_global_tab_counters_remain_global_after_account_and_day_changes(operations, owner, db, page):
    service, _, flow = operations
    sync_returns(operations, owner)
    primary = flow[3]
    other = flow[0].connections.create(owner, "Другой кабинет", "123129", SecretStr("synthetic-other-key"))
    service.request_sync(owner, other)
    service.perform(Queue(db).claim(120))
    service.create_daily(owner, uuid4(), date(2026, 11, 28), primary)
    with db.transaction() as tx:
        templates = list(tx.scalars(select(ReturnRecord)))
        for original in templates:
            tx.add(
                ReturnRecord(
                    account_id=original.account_id,
                    external_id="pickup-only",
                    posting_number="pickup-posting",
                    state="pickup",
                    source_status="ArrivedAtReturnPlace",
                    status_label="К выдаче",
                    items=original.items,
                    barcodes=["pickup-code"],
                    observed_at=original.observed_at,
                    last_run_id=original.last_run_id,
                )
            )
    browser, _ = page
    browser.goto(f"http://testserver/returns?tab=acceptance&account_id={primary}&day=2026-11-28")
    expect(browser.locator('[data-return-counter="pickup"]')).to_have_text("2")
    expect(browser.locator('[data-return-counter="acceptance"]')).to_have_text("2")
    browser.get_by_label("Дата получения", exact=True).fill("2026-11-29")
    expect(browser.locator('[data-return-counter="acceptance"]')).to_have_text("1")
    expect(browser.locator('[data-return-counter="pickup"]')).to_have_text("2")
    browser.locator(".returns-accounts a").filter(has_text="Другой кабинет").click()
    expect(browser.locator('[data-return-counter="acceptance"]')).to_have_text("1")
    expect(browser.locator("[data-return-day]")).to_have_value("2026-11-29")
    expect(browser.locator('[data-return-account-count="' + str(other) + '"]')).to_have_text("0")


def test_fresh_pickup_from_overlapping_sync_is_not_marked_missing(operations, owner, db):
    service, _, flow = operations
    row = sync_returns(operations, owner)[0]
    manual = service.request_sync(owner, flow[3], day=date(2026, 11, 28))["run_ids"][0]
    background = service.request_sync(owner, flow[3])["run_ids"][0]
    with db.transaction() as tx:
        run = tx.get(ReturnSync, UUID(manual))
        run.started_at = datetime.now(UTC)
        record = tx.get(ReturnRecord, UUID(row["id"]))
        record.state = "pickup"
        record.last_run_id = UUID(background)
        record.observed_at = run.started_at + timedelta(seconds=1)
        tx.flush()
        service._complete(tx, run)
        assert record.state == "pickup"


def test_selected_day_history_prevents_lossy_downgrade(operations, owner, db, settings):
    operations[0].request_sync(owner, day=date(2026, 11, 28))
    with pytest.raises(RuntimeError, match="Return day history exists"):
        command.downgrade(migration_config(settings), "0028_order_refresh")
    with db.transaction() as tx:
        assert tx.scalar(text("SELECT version_num FROM pack_v2.alembic_version")) == SCHEMA_REVISION


def test_worker_dispatches_selected_day_read(operations, owner, db, identity):
    service = operations[0]
    run_id = service.request_sync(owner, day=date(2026, 11, 28))["run_ids"][0]
    worker(db, identity, once=True, returns=service, returns_minutes=0)
    run = saved(db, run_id)
    assert run.status == "succeeded" and run.day == date(2026, 11, 28)


def test_pickup_and_received_have_separate_schedules_and_missing_checks(operations, owner, db, monkeypatch):
    from test_operations import return_raw

    service, _, flow = operations
    remote = flow[2]
    remote.return_rows = [return_raw("101", "ArrivedAtReturnPlace"), return_raw("102")]
    handler, filters = remote.handle, []

    def observe(request):
        if request.url.path == "/v1/returns/list":
            filters.append(json.loads(request.content)["filter"])
        return handler(request)

    monkeypatch.setattr(remote, "handle", observe)

    def run_next(stream):
        job = Queue(db).claim()
        assert job.kind == "returns.sync"
        service.perform(job)
        run = saved(db, job.payload["run_id"])
        assert run.stream == stream and run.status == "succeeded", run.error
        return run

    service.schedule(10)
    service.schedule(10)
    pickup = run_next("pickup")
    assert filters == [{"visual_status_name": "ArrivedAtReturnPlace"}]
    assert service.pickup_count(owner) == 1
    assert service.listing(owner, state="received")["total"] == 0
    remote.return_rows = [return_raw("102")]
    received = run_next("received")
    assert list(filters[1]) == ["visual_status_change_moment"]
    assert service.pickup_count(owner) == 1
    assert service.listing(owner, state="received")["total"] == 1
    with db.transaction() as tx:
        tx.get(ReturnSync, pickup.id).created_at -= timedelta(minutes=11)
        tx.get(ReturnSync, received.id).created_at -= timedelta(minutes=11)
    service.schedule(10)
    run_next("received")
    assert Queue(db).claim() is None and service.pickup_count(owner) == 1
    with db.transaction() as tx:
        tx.get(ReturnSync, pickup.id).created_at -= timedelta(minutes=20)
    service.schedule(10)
    run_next("pickup")
    assert Queue(db).claim() is None and service.pickup_count(owner) == 0
