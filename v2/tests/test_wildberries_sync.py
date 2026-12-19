"""WB eDBS orders and physical seller returns in the same v2 account."""

import json
from datetime import UTC, date, datetime, timedelta
from functools import partial
from uuid import UUID, uuid4

import httpx
import pytest
from conftest import login
from pydantic import SecretStr
from sqlalchemy import select
from test_orders import execute, saved_run
from test_wildberries_catalog import ANOTHER_SIZE, Content
from test_wildberries_edbs import BARCODE, NUMBER, OTHER, STICKER, TOKEN
from test_wildberries_edbs import workflow as workflow  # noqa: F401

from pack_v2.infrastructure.jobs import Queue
from pack_v2.integrations.contracts import WildberriesCredentials
from pack_v2.integrations.reading import AccountSource, ReadError
from pack_v2.integrations.wildberries import access, returns
from pack_v2.integrations.wildberries.reader import WildberriesReadAdapter
from pack_v2.integrations.wildberries.transport import (
    ANALYTICS_PING,
    BASE,
    DATES,
    NEW,
    RETURNS,
    STATUS,
    WildberriesTransport,
)
from pack_v2.modules.orders.models import Shipment
from pack_v2.modules.returns.models import ReturnRecord, ReturnSync
from pack_v2.modules.returns.public import ReturnBarcodeMismatch
from pack_v2.modules.system_update import diagnostics

DAY = date(2025, 12, 9)
NOW = datetime(2025, 12, 9, 9, tzinfo=UTC)
PRIVATE = "sensitive-customer-data"
ASSIGNMENT = {
    "deliveryType": "edbs",
    "id": NUMBER,
    "nmId": 75,
    "createdAt": "2025-12-08T09:00:00Z",
    "skus": [BARCODE],
    "rid": "srid",
    "warehouseId": 21,
    "requiredMeta": None,
}
REPORT = {
    "orderId": NUMBER,
    "nmId": 75,
    "sku": BARCODE,
    "srid": "srid",
    "shkId": 23411783472,
    "stickerId": "00918273645",
    "subjectName": "Муфты",
    "returnStatus": "Готов к выдаче",
    "dstOfficeAddress": "Пункт выдачи",
    "readyToReturnDt": "2025-12-08T10:30:00",
    "expiredDt": "2099-12-15T17:00:00",
    "completedDt": None,
    "kiz": PRIVATE,
}


def adapter(handler):
    return WildberriesReadAdapter(
        AccountSource(uuid4(), "wildberries", 1),
        WildberriesCredentials(SecretStr(TOKEN)),
        transport=httpx.MockTransport(handler),
        wait=lambda _: None,
    )


@pytest.mark.parametrize("errors", [{}, {"errors": None}, {"errors": []}])
def test_wb_orders_optional_fields_and_delivery_window(errors):
    def respond(request):
        path = request.url.path
        if path == NEW:
            return httpx.Response(
                200,
                json={
                    "orders": [
                        dict(
                            ASSIGNMENT,
                            address={"fullAddress": "Москва,\u00a0ул.\nПример"},
                            skus=["", None, int(BARCODE)],
                        ),
                        dict(ASSIGNMENT, id=OTHER, deliveryType="dbs"),
                    ]
                },
            )
        if path == DATES:
            assert json.loads(request.content) == {"orders": [NUMBER]}
            return httpx.Response(
                200, json={"orders": [{"id": NUMBER, "dDate": "2025-12-09T00:00:00Z", "dTimeTo": "24:00:00"}]}
            )
        if path == BASE:
            return httpx.Response(
                200, json={"orders": [dict(ASSIGNMENT, id=OTHER, skus=None, warehouseId=0)], "next": "0"}
            )
        assert path == STATUS
        assert json.loads(request.content) == {"ordersIds": [OTHER]}
        return httpx.Response(
            200, json={"orders": [dict(errors, orderId=OTHER, supplierStatus="receive", wbStatus="sold")]}
        )

    with adapter(respond) as reader:
        shipments = [
            item
            for page in reader.iter_shipments(NOW - timedelta(days=1), NOW, states=None)
            for item in page.items
        ]
    assert [s.state for s in shipments] == ["awaiting_assembly", "delivered"]
    assert shipments[0].deadline == datetime(2025, 12, 9, 21, tzinfo=UTC)
    assert shipments[0].delivery_details["address"] == "Москва, ул. Пример"
    assert [r.value for r in shipments[0].items[0].product_references if r.kind == "wb_barcode"] == [BARCODE]


def test_wb_bad_assignment_is_diagnosed_without_losing_good_rows(workflow, owner, db):
    app, _, account = workflow

    def respond(request):
        if request.url.path == NEW:
            return httpx.Response(
                200, json={"orders": [dict(ASSIGNMENT, id=OTHER, nmId=PRIVATE), ASSIGNMENT]}
            )
        if request.url.path == DATES:
            return httpx.Response(
                200, json={"orders": [{"id": NUMBER, "dDate": "2025-12-09", "dTimeTo": "—"}]}
            )
        assert request.url.path == BASE
        return httpx.Response(200, json={"orders": [], "next": 0})

    app.connections.wildberries_reader_factory = partial(
        WildberriesReadAdapter, transport=httpx.MockTransport(respond), wait=lambda _: None
    )
    run, _ = execute(app.orders, owner, account, db)
    saved = saved_run(db, run)
    assert saved.status == "failed" and saved.items == 1
    with db.transaction() as tx:
        shipment = tx.scalars(select(Shipment)).one()
        assert shipment.deadline is None and not shipment.needs_review
    today = datetime.now(diagnostics.MSK).date()
    log = diagnostics.export(db, None, today, today)
    assert f"method={NEW}" in log and "field=nmId" in log and "kind=invalid_response" in log
    assert PRIVATE not in log and TOKEN not in log


def test_status_errors_do_not_allow_assembly():
    def respond(request):
        if request.url.path == NEW:
            return httpx.Response(200, json={"orders": [ASSIGNMENT]})
        assert request.url.path == STATUS
        return httpx.Response(
            200,
            json={
                "orders": [
                    {
                        "orderId": NUMBER,
                        "errors": [{"code": 409, "detail": PRIVATE}],
                        "supplierStatus": "new",
                        "wbStatus": "waiting",
                    }
                ]
            },
        )

    with adapter(respond) as reader, pytest.raises(ReadError) as caught:
        reader.get_shipment(str(NUMBER))
    assert (
        caught.value.operation == STATUS
        and caught.value.field == "errors"
        and PRIVATE not in str(caught.value)
    )


def test_report_pages_and_local_day(monkeypatch):
    monkeypatch.setattr(returns, "PAGE_SIZE", 1)
    rows = [
        REPORT,
        dict(REPORT, srid="in-transit", readyToReturnDt=None, returnStatus="В пути в пвз"),
        dict(REPORT, srid="done", completedDt="2025-12-08T22:00:00Z"),
        dict(REPORT, srid="other-day", completedDt="2025-12-08T23:59:59"),
        dict(REPORT, srid="expired", expiredDt="2025-12-08T23:59:59"),
    ]
    offsets = []

    def respond(request):
        assert request.url.path == RETURNS and request.url.host == "seller-analytics-api.wildberries.ru"
        assert request.method == "GET" and request.headers["Authorization"] == TOKEN
        params = request.url.params
        assert (
            params["dateTo"] == DAY.isoformat()
            and params["dateFrom"] == (DAY - timedelta(days=30)).isoformat()
        )
        offset = int(params["offset"])
        offsets.append(offset)
        return httpx.Response(200, json={"count": len(rows), "report": [rows[offset]]})

    with adapter(respond) as reader:
        pages = list(reader.iter_returns(NOW, NOW))
    assert offsets == list(range(len(rows))) and pages[-1].is_last
    assert [item.state for page in pages for item in page.items] == [
        "pickup",
        "transit",
        "received",
        "closed",
    ]
    assert PRIVATE not in str(pages)


@pytest.mark.parametrize(
    "response,kind",
    [
        ({"report": [], "count": 1}, "incomplete"),
        ({"report": [REPORT, REPORT], "count": 2}, "pagination"),
        ({"report": [dict(REPORT, completedDt="bad")], "count": 1}, "invalid_response"),
    ],
)
def test_report_bad_pages_fail_safely(response, kind):
    with adapter(lambda _: httpx.Response(200, json=response)) as reader, pytest.raises(ReadError) as caught:
        list(reader.iter_returns(NOW, NOW))
    assert caught.value.operation == RETURNS and caught.value.kind == kind


def test_report_throttling_and_access_error():
    with (
        adapter(lambda _: httpx.Response(429, headers={"X-Ratelimit-Retry": "1800"})) as reader,
        pytest.raises(ReadError) as caught,
    ):
        list(reader.iter_returns(NOW, NOW))
    assert caught.value.retry_after == 1800 and caught.value.kind == "rate_limited"
    with (
        adapter(lambda _: httpx.Response(403, json={"detail": PRIVATE})) as reader,
        pytest.raises(ReadError) as caught,
    ):
        list(reader.iter_returns(NOW, NOW))
    assert "Аналитика" in str(caught.value) and PRIVATE not in str(caught.value)


def test_report_workflow_and_variant_scan(workflow, owner, db, client):
    app, remote, account = workflow
    catalog = Content(remote)
    report = dict(REPORT)

    def respond(request):
        if request.url.path != RETURNS:
            return catalog.reply(request)
        if not report:
            return httpx.Response(204)
        return httpx.Response(200, json={"count": 1, "report": [report]})

    app.connections.wildberries_reader_factory = partial(
        WildberriesReadAdapter, transport=httpx.MockTransport(respond), wait=lambda _: None
    )
    execute(app.catalog, owner, account, db)
    execute(app.orders, owner, account, db)
    login(client)
    assert "Wildberries · WB" in client.get("/returns").text
    csrf = client.get("/api/v2/me").json()["csrf"]

    def sync():
        result = client.post(
            "/api/v2/returns/sync",
            headers={"x-csrf-token": csrf},
            json={"account_id": str(account), "day": DAY.isoformat()},
        )
        assert result.status_code == 202, result.text
        run_id = UUID(result.json()["run_ids"][0])
        job = Queue(db).claim(120)
        assert job.kind == "returns.sync_day"
        app.returns.perform(job)
        with db.transaction() as tx:
            row = tx.get(ReturnSync, run_id)
            assert row.status == "succeeded", row.error

    app.returns.schedule(10)
    for stream in ("pickup", "received"):
        job = Queue(db).claim(120)
        assert job.kind == "returns.sync"
        app.returns.perform(job)
        with db.transaction() as tx:
            run = tx.get(ReturnSync, UUID(job.payload["run_id"]))
            assert run.stream == stream and run.status == "succeeded"
    assert app.returns.pickup_count(owner) == 1
    assert "Муфты Wildberries" in client.get(f"/returns?account_id={account}").text
    for code in (REPORT["stickerId"], str(REPORT["shkId"]), STICKER):
        result = app.returns.scan_return(owner, code, account)
        assert result["state"] == "pickup" and PRIVATE not in str(result)
    report.clear()
    sync()
    assert app.returns.pickup_count(owner) == 1
    report.update(REPORT, completedDt="2025-12-09T00:15:00", returnStatus="Выдан")
    sync()
    assert app.returns.pickup_count(owner) == 0
    assert app.returns.daily_preview(owner, DAY, account)["count"] == 1
    with db.transaction() as tx:
        record = tx.scalars(select(ReturnRecord)).one()
        assert record.order_id == tx.scalar(select(Shipment.order_id))
        assert record.received_at == datetime(2025, 12, 8, 21, 15, tzinfo=UTC)
        assert PRIVATE not in str(vars(record))
    act_id = UUID(app.returns.create_daily(owner, uuid4(), DAY, account)["act_id"])
    act = app.returns.detail(owner, act_id)
    assert not act["unlinked"]

    def scan(code):
        return app.returns.change(
            owner, uuid4(), act_id, act["revision"], action="scan", code=code, return_id=UUID(result["id"])
        )

    with pytest.raises(ReturnBarcodeMismatch):
        scan(ANOTHER_SIZE)
    assert scan(BARCODE)["act"]["lines"][0]["decision"] == "accepted"


def test_analytics_denial_independent_of_orders_and_catalog(workflow, owner, monkeypatch):
    app, remote, account = workflow
    content = Content(remote)

    def respond(request):
        if request.url.path == ANALYTICS_PING:
            return httpx.Response(403, json={"detail": PRIVATE})
        return content.reply(request)

    monkeypatch.setattr(
        access,
        "WildberriesTransport",
        partial(WildberriesTransport, transport=httpx.MockTransport(respond), wait=lambda _: None),
    )
    results = app.connections.verify(owner, account, 0)
    assert {r["code"]: r["status"] for r in results} == {
        "orders": "passed",
        "products": "passed",
        "returns": "denied",
    }
    assert "Аналитика" in results[2]["message"] and PRIVATE not in str(results)


def test_receipt_needs_evidence_and_an_expired_pickup_leaves_the_queue():
    source = AccountSource(uuid4(), "wildberries", 1)

    def state(**fields):
        return returns.normalize(source, dict(REPORT, **fields), NOW).state

    assert state(returnStatus="Выдан продавцу", completedDt=None) == "unknown"
    assert state(returnStatus="В пути", readyToReturnDt=None) == "transit"
    assert state(returnStatus="Готов к выдаче", readyToReturnDt=None) == "pickup"
    assert state(returnStatus="Отменён") == "closed"
    assert state(completedDt="2099-12-10T13:12:00") == "unknown"
    assert state(expiredDt="2025-12-09T11:59:59") == "closed"


def test_conflicting_report_cannot_release_another_orders_marking(workflow, owner, db):
    app, _, account = workflow
    execute(app.orders, owner, account, db)
    with db.transaction() as tx:
        for rid, number, code in (
            ("other", NUMBER, BARCODE),
            ("srid", OTHER, BARCODE),
            ("srid", NUMBER, ANOTHER_SIZE),
        ):
            items = [{"references": [["product_id", "75"], ["wb_barcode", code]]}]
            assert app.orders.return_link(tx, account, str(number), str(number), rid, wb_items=items) == (
                None,
                None,
            )


def test_empty_orders_and_report_are_not_errors_but_provider_failures_are():
    def respond(request):
        if request.url.path == NEW:
            return httpx.Response(200, json={"orders": None})
        if request.url.path == BASE:
            return httpx.Response(200, json={"orders": [], "next": 0})
        return httpx.Response(200, json={"count": 0, "report": None})

    with adapter(respond) as reader:
        assert list(reader.iter_shipments(NOW, NOW, states=None))[-1].is_last
        assert list(reader.iter_returns(NOW, NOW))[-1].items == ()
    with (
        adapter(lambda _: httpx.Response(200, json={"orders": None, "error": PRIVATE})) as reader,
        pytest.raises(ReadError) as caught,
    ):
        list(reader.iter_shipments(NOW, NOW))
    assert caught.value.operation == NEW and PRIVATE not in str(caught.value)


def test_warehouse_directory():
    def handle(request):
        assert request.method == "GET"
        assert request.url.path == "/api/v3/warehouses"
        return httpx.Response(200, json=[{"id": 42, "name": "Склад 42"}])

    with adapter(handle) as reader:
        assert reader.warehouses() == {"42": ("Склад 42", [])}
