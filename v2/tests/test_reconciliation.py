"""Manual reconciliation is separate from warehouse orders, even for unmatched Excel rows."""

import json
from dataclasses import replace
from datetime import date
from hashlib import sha256
from io import BytesIO

import httpx
import pytest
from conftest import PASSWORD, login
from fastapi.testclient import TestClient
from openpyxl import Workbook
from playwright.sync_api import expect
from pydantic import SecretStr
from sqlalchemy import select
from test_native_database import native_admin as native_admin
from test_orders import counts, execute, posting
from test_orders import setup_orders as setup_orders
from test_orders_interface import order_page as order_page
from test_orders_interface import workspace as workspace
from test_security_controls import limited_role as limited_role

from pack_v2.bootstrap.app import create_app
from pack_v2.cli import worker
from pack_v2.infrastructure.jobs import Queue
from pack_v2.infrastructure.models import AuditEvent
from pack_v2.modules.reconciliation.api import API, PAGE
from pack_v2.modules.reconciliation.public import Reconciliation
from pack_v2.modules.reconciliation.workbook import read
from pack_v2.shared.errors import Conflict, DomainError, Forbidden

NUMBER = "000001-0001-1"
OTHER = "000001-0001-2"
SKU = "634662543"
DAY = date(2025, 10, 27)


def report(rows, month=11, number="200"):
    book = Workbook()
    sheet = book.active
    sheet.title = "Отчет о реализации"
    # Deliberately use an issue date different from both shipment and period end.
    sheet["E3"] = f"Отчёт о реализации № {number} от 02.{month + 1}.2025"
    end = 31 if month == 10 else 30
    sheet["E4"] = f"Реализация товаров за период с 01.{month}.2025 по {end}.{month}.2025"
    for cell, value in {
        "B13": "Название товара",
        "C13": "Артикул",
        "D13": "SKU",
        "E13": "Штрих-код товара",
        "F13": "Реализовано",
        "J13": "Возвращено клиентом",
        "N13": "Отправление",
        "H14": "Кол-во",
        "L14": "Кол-во",
        "N14": "Номер",
        "O14": "Дата",
    }.items():
        sheet[cell] = value
    sheet.append([None, *range(1, 15)])
    for i, (shipment, sku, sold, returned) in enumerate(rows, 1):
        sheet.append(
            [
                i,
                "Тестовый товар",
                "TEST-01",
                sku,
                "0123456789012",
                None,
                None,
                sold,
                None,
                None,
                None,
                returned,
                None,
                shipment,
                DAY,
            ]
        )
    sheet.append([None, "Итого"])
    output = BytesIO()
    book.save(output)
    return output.getvalue()


@pytest.fixture
def service(setup_orders, db, monkeypatch):
    _, catalog, connections, _, remote = setup_orders
    handle = remote.handle
    remote.return_calls = []
    remote.return_status = 200
    remote.returns = []

    def transport(request):
        if request.url.path != "/v1/returns/list":
            return handle(request)
        assert db.engine.pool.checkedout() == 0
        payload = json.loads(request.content)
        remote.return_calls.append(payload)
        return httpx.Response(remote.return_status, json={"returns": remote.returns, "has_next": False})

    monkeypatch.setattr(remote, "handle", transport)
    return Reconciliation(db, connections, catalog)


@pytest.mark.parametrize(
    "data",
    [
        b"bad",
        report([]),
        report([(NUMBER, SKU, 0, 0)]),
        report([(NUMBER, SKU, 1, 0), (OTHER, SKU, "=1+1", 0)]),
        report([("invalid", SKU, 1, None)]),
    ],
)
def test_bad_workbook_is_rejected(data):
    with pytest.raises(DomainError):
        read(data)


def test_months_dates_counts_and_safe_clear(service, setup_orders, owner, db):
    _, _, connections, account, remote = setup_orders
    other = connections.create(owner, "Second", "4321", SecretStr("synthetic-key"))
    october = report([(NUMBER, SKU, 1, None), (NUMBER, SKU, 2, None)], 10, "100")
    november = report([(NUMBER, SKU, None, 1), (OTHER, SKU, 1, 1)])
    assert service.upload(owner, account, october) == {"number": "100", "postings": 1, "duplicate": False}
    assert service.upload(owner, account, october)["duplicate"]
    assert service.upload(owner, account, november)["postings"] == 2
    assert not service.listing(owner, other)["rows"]
    service.upload(owner, other, november)
    with pytest.raises(Conflict):
        service.upload(owner, account, report([(OTHER, SKU, 1, None)], number="300"))
    values = service.listing(owner, account)
    assert values["counts"] == dict(all=2, sold=0, both=2, returned=0, missing=0, report_only=2)
    first, second = values["rows"]
    assert first["number"] == NUMBER and first["day"] == DAY and first["state"] is None
    product = first["products"][0]
    sale, refund = product["sales"][0], product["returns"][0]
    assert (sale["day"], sale["number"], sale["quantity"]) == (date(2025, 11, 2), "100", 3)
    assert (refund["day"], refund["number"], refund["quantity"]) == (date(2025, 12, 2), "200", 1)
    assert second["products"][0]["sales"] == second["products"][0]["returns"]
    only = service.listing(
        owner, account, report="200", tab="returned", state="absent", q="0123456789012", since=DAY, until=DAY
    )
    assert only["counts"]["returned"] == 1 and only["rows"][0]["products"][0]["sales"] == []
    assert not service.listing(owner, account, since=date(2025, 11, 1))["rows"]
    assert not service.listing(owner, account, q="absent")["rows"]
    with pytest.raises(Conflict):
        service.clear(owner, account, "200", "outdated")
    service.clear(owner, account, "200", sha256(november).hexdigest())
    kept = service.listing(owner, account)
    assert kept["counts"]["all"] == kept["counts"]["sold"] == 1
    assert kept["rows"][0]["products"][0]["sales"] == product["sales"]
    assert kept["rows"][0]["products"][0]["returns"] == []
    assert service.listing(owner, other)["counts"]["all"] == 2
    assert not remote.calls and not any(counts(db).values())


def test_manual_load_merge_refresh_and_clear(service, setup_orders, db, owner, identity):
    _, catalog, _, account, remote = setup_orders
    execute(catalog, owner, account, db)
    remote.calls.clear()
    data = report([(NUMBER, SKU, 1, None)])
    service.upload(owner, account, data)
    assert service.listing(owner, account)["counts"]["report_only"] == 1
    assert service.status(owner, account) is None
    remote.postings = [
        posting(n, in_process_at="2025-10-27T08:00:00Z") for n in (NUMBER, OTHER, "000002-0001-1")
    ]
    run = service.request(owner, account, DAY, DAY)
    assert run == service.request(owner, account, DAY, DAY)
    with pytest.raises(Conflict):
        service.request(owner, account, DAY, date(2025, 11, 1))
    assert not remote.calls
    worker(db, identity, once=True, reconciliation=service)
    status = service.status(owner, account)
    assert status["status"] == "succeeded" and status["pages"] == 2 and status["items"] == 3
    assert [call[0] for call in remote.calls] == ["/v4/posting/fbs/list"] * 2
    assert remote.calls[0][1]["filter"] == dict(
        since="2025-10-26T21:00:00.000Z", to="2025-10-27T20:59:59.999Z"
    )
    result = service.listing(owner, account)
    assert result["counts"] == dict(all=3, sold=1, returned=0, both=0, missing=2, report_only=0)
    products = result["rows"][0]["products"]
    assert len(products) == 2 and [p["sku"] for p in products if p["sales"]] == [SKU]
    assert not service.listing(owner, account, q="quantity")["rows"]
    assert service.listing(owner, account, q="PF-M02")["counts"]["all"] == 3
    assert service.listing(owner, account, q="OZN6225436164")["counts"]["all"] == 3
    remote.postings = [posting(NUMBER, status="delivered", in_process_at="2025-10-27T08:00:00Z")]
    service.request(owner, account, DAY, DAY)
    worker(db, identity, once=True, reconciliation=service)
    worker(db, identity, once=True, reconciliation=service)
    service.clear(owner, account, "200", sha256(data).hexdigest())
    result = service.listing(owner, account, state="delivered", tab="missing")
    assert result["counts"]["missing"] == 1 and result["rows"][0]["number"] == NUMBER
    assert service.listing(owner, account)["counts"]["all"] == 3
    assert not any(counts(db).values())


def test_access_and_explicit_period(service, setup_orders, client, owner, identity):
    _, _, _, account, remote = setup_orders
    client.app.state.reconciliation = service
    restricted = replace(owner, role="packer", sections=frozenset({"reports"}), account_ids=frozenset())
    for fn, args in [
        (service.listing, ()),
        (service.upload, (b"",)),
        (service.clear, ("1", "2")),
        (service.preview_clear_orders, ()),
        (service.clear_orders, ("all", "x")),
        (service.request, (DAY, DAY)),
        (service.status, ()),
    ]:
        with pytest.raises(Forbidden):
            fn(restricted, account, *args)
    login(client)
    assert client.get(PAGE).status_code == 200
    csrf = client.get("/api/v2/me").json()["csrf"]
    form = {"account_id": str(account), "csrf": csrf}
    assert client.post(API + "/sync", data=form).status_code == 422
    assert (
        client.post(API + "/sync", data=dict(form, since="2025-10-02", until="2025-10-01")).status_code == 400
    )
    assert (
        client.post(API + "/clear", data=dict(form, csrf="wrong", number="1", digest="x")).status_code == 403
    )
    assert (
        client.post(API + "/sync", data=dict(form, since=DAY.isoformat(), until=DAY.isoformat())).status_code
        == 202
    )
    assert client.get(API + "/sync", params={"account_id": account}).json()["status"] == "queued"
    assert client.get(PAGE).status_code == 200
    assert not remote.calls
    identity.create_user(owner, "no-report", PASSWORD, "packer", frozenset({"orders"}))
    client.cookies.clear()
    login(client, "no-report")
    assert client.get(PAGE).status_code == 403


def test_upload_and_deletion_in_browser(order_page, workspace, client, service, owner, db):
    _, account, _, remote = workspace
    service.upload(owner, account, report([(NUMBER, SKU, 1, None)], 10, "100"))
    calls = len(remote.calls)
    client.app.state.reconciliation = service
    page = order_page
    page.goto(f"http://testserver{PAGE}?account_id={account}")
    page.locator("[data-open-import]").click()
    page.locator("dialog input[type=file]").set_input_files(
        {
            "name": "report.xlsx",
            "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "buffer": report([(NUMBER, SKU, None, 1)]),
        }
    )
    page.locator("dialog[data-import] button[type=submit]").click()
    expect(page.locator(".rc-results time")).to_have_text(["02.11.2025", "02.12.2025"])
    page.locator("[data-edit-status=sale]").click()
    editor = page.locator("dialog[data-status-editor]")
    expect(editor.locator("[name=label]")).to_have_value("Реализован")
    editor.locator("[name=label]").fill("Проверено вручную")
    editor.locator("[value=blue]").check()
    editor.locator("button.primary").click()
    expect(page.locator(".rc-results .badge.accent")).to_have_text("Проверено вручную")
    expect(page.locator(".rc-results .badge.err")).to_have_text("Возвращен")
    expect(page.locator(".rc-results time")).to_have_text(["02.11.2025", "02.12.2025"])
    page.locator("[data-edit-status=sale]").click()
    editor.locator("[data-default-status]").click()
    expect(page.locator(".rc-results .badge.ok")).to_have_text("Реализован")
    page.locator("[data-pick-day]").click()
    for field in ("since", "until"):
        expect(page.locator(f"[data-load-orders] [name={field}]")).to_have_value(DAY.isoformat())
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator(".rc-history summary").click()
    page.locator("[data-clear='200']").click()
    dialog = page.locator("dialog[data-delete]")
    expect(dialog).to_contain_text("№ 200")
    dialog.locator("[data-dismiss]").click()
    expect(page.locator(".rc-results time")).to_have_count(2)
    page.locator("[data-clear='200']").click()
    dialog.locator("[type=submit]").click()
    expect(page.locator(".rc-results time")).to_have_text(["02.11.2025"])
    assert len(remote.calls) == calls
    assert service.status(owner, account) is None
    remote.postings = [posting(NUMBER, status="delivered", in_process_at="2025-10-27T08:00:00Z")]
    remote.returns = [client_return(NUMBER)]
    page.locator("[data-pick-day]").click()
    page.locator("[data-load-orders] button[type=submit]").click()
    expect(page.locator("[data-sync-summary]")).to_contain_text("В очереди")
    service.perform(Queue(db).claim())
    expect(page.locator("[data-sync-summary]")).to_contain_text("Загружено", timeout=10000)
    expect(page.locator(".rc-results")).to_contain_text("Доставлен")
    expect(page.locator(".rc-results time")).to_have_text(["02.11.2025"])
    expect(page.locator(".rc-return .badge")).to_have_text("Возврат")
    expect(page.locator(".rc-return")).to_contain_text("В пункте выдачи")
    expect(page.locator(".rc-results tr").filter(has_text="PF-F02").locator(".rc-return")).to_have_count(0)
    assert len(remote.return_calls) == 1
    assert len(remote.calls) == calls + 1


def test_month_boundary_and_rate_limit(service, setup_orders, owner, db):
    _, _, _, account, remote = setup_orders
    remote.postings = []
    service.request(owner, account, date(2025, 10, 1), date(2025, 10, 31))
    service.perform(Queue(db).claim())
    assert [c[1]["filter"] for c in remote.calls] == [
        dict(since="2025-09-30T21:00:00.000Z", to="2025-10-30T20:59:59.999Z"),
        dict(since="2025-10-30T21:00:00.000Z", to="2025-10-31T20:59:59.999Z"),
    ]
    remote.fbs_mode = "rate"
    run = service.request(owner, account, DAY, DAY)
    service.perform(Queue(db).claim())
    status = service.status(owner, account)
    assert status["status"] == "retrying" and status["retry_at"]
    assert service.request(owner, account, DAY, DAY) == run
    assert len(remote.calls) == 3


def test_staff_can_only_see_and_change_assigned_reports(
    service, setup_orders, limited_role, owner, identity, db
):
    _, _, connections, allowed, _ = setup_orders
    other = connections.create(owner, "Hidden", "000333", SecretStr("test-key"))
    data = report([(OTHER, SKU, 1, 1)])
    service.upload(owner, other, data)
    service.request(owner, allowed, DAY, DAY)
    service.perform(Queue(db).claim())
    identity.create_user(owner, "reconciler", PASSWORD, "packer", frozenset({"reports"}), [allowed])
    with TestClient(create_app(limited_role), follow_redirects=False) as c:
        login(c, "reconciler")
        html = c.get(PAGE)
        assert html.status_code == 200 and "Hidden" not in html.text and OTHER not in html.text
        assert c.get(PAGE, params={"account_id": str(other)}).status_code == 403
        csrf = c.get("/api/v2/me").json()["csrf"]
        form = dict(csrf=csrf, number="200", digest=sha256(data).hexdigest())
        assert c.post(API + "/clear", data=dict(form, account_id=str(other))).status_code == 403
        assert c.get(API + "/clear-orders/preview", params={"account_id": str(other)}).status_code == 403
        mark = dict(
            csrf=csrf, posting="59511155-0034-1", sku=SKU, kind="return", label="Уточнить", color="red"
        )
        assert c.post(API + "/status", data=dict(mark, account_id=str(other))).status_code == 403
        assert c.post(API + "/status", data=dict(mark, account_id=str(allowed))).status_code == 200
        assert "Уточнить" in c.get(PAGE, params={"tab": "document"}).text
        clear_form = dict(form, account_id=str(other), scope="all")
        assert c.post(API + "/clear-orders", data=clear_form).status_code == 403
        preview = c.get(API + "/clear-orders/preview", params={"account_id": str(allowed)}).json()
        clear_form = dict(csrf=csrf, account_id=str(allowed), scope="all", digest=preview["all"]["digest"])
        assert c.post(API + "/clear-orders", data=clear_form).json() == {"removed": 1}
        result = c.post(
            API + "/import",
            data=dict(csrf=csrf, account_id=str(allowed)),
            files={"file": ("report.xlsx", data)},
        )
        assert result.status_code == 200 and not result.json()["duplicate"]
        assert OTHER in c.get(PAGE).text
        assert c.post(API + "/clear", data=dict(form, account_id=str(allowed))).status_code == 200
    assert service.listing(owner, other)["counts"]["all"] == 1


def test_status_per_movement_same_report_and_stale_edits(service, setup_orders, owner, client):
    _, _, connections, account, remote = setup_orders
    other = connections.create(owner, "Other", "123321", SecretStr("test-key"))
    data = report([(NUMBER, SKU, 1, 1), (OTHER, SKU, 1, None)])
    service.upload(owner, account, data)
    client.app.state.reconciliation = service
    login(client)
    csrf = client.get("/api/v2/me").json()["csrf"]

    def movements():
        return service.listing(owner, account, tab="both")["rows"][0]["products"][0]

    first = movements()
    form = dict(
        csrf=csrf,
        account_id=str(account),
        version=str(first["sales"][0]["version"]),
        kind="return",
        label="Приняли на складе",
        color="green",
    )

    def save(**kwargs):
        return client.post(API + "/status", data={**form, **kwargs}).status_code

    assert save(csrf="bad") == 403
    assert save(account_id=str(other)) == 409
    assert save(color="bad") == 400 and save(label="   ") == 400 and save(kind="wrong") == 400
    other_version = service.listing(owner, account, tab="sold")["rows"][0]["products"][0]["sales"][0][
        "version"
    ]
    assert save(version=str(other_version)) == 400
    assert save() == 200
    assert save() == 409
    updated = movements()
    assert updated["returns"][0]["label"] == form["label"]
    assert updated["sales"][0]["label"] is None
    version = str(updated["returns"][0]["version"])
    assert save(version=version, kind="sale", label="Ожидает проверки", color="red") == 200
    found = service.listing(owner, account, q="проверки")
    assert found["counts"]["all"] == found["counts"]["both"] == 1
    assert service.upload(owner, account, data)["duplicate"]
    both = movements()
    assert both["sales"][0]["color"] == "red" and both["returns"][0]["color"] == "green"
    assert save(version=str(both["sales"][0]["version"]), reset="true") == 200
    last = movements()
    assert last["sales"][0]["color"] == "red" and last["returns"][0]["label"] is None
    service.clear(owner, account, "200", sha256(data).hexdigest())
    service.upload(owner, account, data)
    assert save(version=str(last["sales"][0]["version"])) == 409
    assert movements()["sales"][0]["label"] is None
    assert not remote.calls


def client_return(number, *, id_=101, sku=SKU, status="ArrivedAtReturnPlace", kind="ClientReturn"):
    return dict(
        id=id_,
        schema="Fbs",
        posting_number=number,
        type=kind,
        product=dict(sku=sku),
        visual={"status": {"sys_name": status, "display_name": "В пункте выдачи"}},
        logistic={"return_date": "2026-03-25T11:00:00Z"},
    )


def test_platform_returns_are_separate_from_spreadsheet_and_scoped_by_sku(service, setup_orders, db, owner):
    _, _, _, account, remote = setup_orders
    remote.postings = [
        posting(n, status="delivered", in_process_at="2025-10-27T08:00:00Z") for n in [NUMBER, OTHER]
    ]
    remote.returns = [
        client_return(NUMBER),
        client_return(NUMBER, id_=102, sku="6225436164", status="Cancelled"),
        client_return(OTHER, id_=103, status="Rejected"),
        client_return(OTHER, id_=104, kind="FullReturn"),
        client_return(OTHER, id_=105, sku="0000001"),
        client_return(OTHER, id_=106, kind="Cancellation"),
        client_return(OTHER, id_=107, status="CrmRejected"),
    ]

    def sync():
        service.request(owner, account, DAY, DAY)
        service.perform(Queue(db).claim())
        return service.status(owner, account)

    assert sync()["status"] == "succeeded"
    assert remote.return_calls == [dict(filter=dict(posting_numbers=[NUMBER, OTHER]), limit=500, last_id=0)]
    service.upload(owner, account, report([(NUMBER, SKU, 1, None), (OTHER, SKU, None, 1)]))

    def matched():
        return service.listing(owner, account, state="returned", since=DAY, until=DAY)

    assert matched()["counts"] == dict(all=1, sold=1, both=0, returned=0, missing=0, report_only=0)
    row = matched()["rows"][0]
    assert row["state"] == "delivered" and row["number"] == NUMBER
    assert [(x["sku"], x["ozon_returns"]) for x in row["products"] if x.get("ozon_returns")] == [
        (SKU, ["В пункте выдачи"])
    ]
    assert service.listing(owner, account, state="delivered")["counts"]["all"] == 2
    assert len(remote.return_calls) == 1
    remote.return_status = 403
    failed = sync()
    assert failed["status"] == "failed" and "возвратов" in failed["error"] and "403" in failed["error"]
    assert not matched()["rows"][0]["products"][0]["returns_checked"]
    remote.return_status = 200
    remote.returns = [{"posting_number": NUMBER, "id": 101}]
    failed = sync()
    assert failed["status"] == "failed" and "Повторите загрузку" in failed["error"]
    assert matched()["counts"]["all"] == 1
    remote.returns = [client_return(NUMBER, status="Cancelled")]
    assert sync()["status"] == "succeeded"
    assert not matched()["rows"]
    assert service.listing(owner, account)["counts"]["returned"] == 1


def test_period_changes_which_operations_are_matched_and_all_counts(service, setup_orders, owner, db):
    _, _, _, account, remote = setup_orders
    service.upload(owner, account, report([(NUMBER, SKU, 1, None)], 10, "100"))
    service.upload(owner, account, report([(NUMBER, SKU, None, 1), (OTHER, SKU, 1, 1)]))
    remote.postings = [
        posting(NUMBER, in_process_at="2025-10-27T08:00:00Z"),
        posting("001-01-1", in_process_at="2025-11-01T20:59:59Z"),
        posting("002-01-1", in_process_at="2025-11-01T21:00:00Z"),
        posting("003-01-1", in_process_at="2025-11-02T20:59:59Z"),
        posting("004-01-1", in_process_at="2025-11-02T21:00:00Z"),
    ]
    service.request(owner, account, DAY, date(2025, 11, 3))
    service.perform(Queue(db).claim())
    calls = len(remote.calls)

    def show(**filters):
        return service.listing(owner, account, **filters)

    assert show(since=DAY, until=DAY)["counts"] == dict(
        all=2, sold=0, both=2, returned=0, missing=0, report_only=1
    )
    date_a, date_b = date(2025, 11, 2), date(2025, 12, 2)
    return_day = show(basis="report", since=date_b, until=date_b)
    assert return_day["counts"] == dict(all=2, sold=0, both=1, returned=1, missing=0, report_only=1)
    assert not return_day["rows"][0]["products"][0]["sales"]
    filters = dict(basis="report", since=date_a, until=date_a)
    for tab in ("all", "sold", "both", "returned", "missing", "report_only"):
        result = show(tab=tab, **filters)
        assert result["counts"] == dict(all=3, sold=1, both=0, returned=0, missing=2, report_only=0)
        assert len(result["rows"]) == result["counts"][tab]
    assert {r["number"] for r in show(tab="missing", **filters)["rows"]} == {"002-01-1", "003-01-1"}
    assert not show(tab="sold", **filters)["rows"][0]["products"][0]["returns"]
    assert not show(report="200", **filters)["rows"]
    assert show(state="awaiting_assembly", q="002-01", **filters)["counts"]["missing"] == 1
    assert show(basis="report", since=date_a, until=date_b)["counts"]["both"] == 2
    assert show(basis="report", until=date_a)["counts"]["sold"] == 1
    assert show(basis="report", since=date_b)["counts"]["returned"] == 1
    with pytest.raises(DomainError):
        show(since=date_b, until=date_a)
    with pytest.raises(DomainError):
        show(basis="unexpected")
    assert len(remote.calls) == calls and not remote.return_calls


def test_period_in_browser_preserves_tab_and_refreshes_counts_without_ozon(
    order_page, workspace, service, owner, db, client
):
    _, account, other, remote = workspace
    client.app.state.reconciliation = service
    service.upload(owner, account, report([(NUMBER, SKU, 1, None)]))
    remote.postings = [posting(OTHER, in_process_at="2025-11-01T09:00:00Z")]
    service.request(owner, account, date(2025, 11, 1), date(2025, 11, 1))
    service.perform(Queue(db).claim())
    calls = len(remote.calls)
    page = order_page
    page.goto(f"http://testserver{PAGE}?account_id={account}&tab=missing")

    def counter(key, value):
        expect(page.locator(f"[data-rc-count={key}]")).to_have_text(str(value))

    counter("all", 2)
    counter("missing", 1)
    page.get_by_role("link", name="Период загрузки").click()
    counter("all", 1)
    counter("document", 0)
    counter("missing", 1)
    expect(page.locator(".rc-results .shipment-number")).to_have_text(OTHER)
    page.locator(".rc-period [name=since]").fill("2025-10-27")
    counter("all", 2)
    page.locator(".rc-period [name=until]").fill("2025-10-27")
    counter("missing", 0)
    counter("document", 1)
    expect(page.locator(".rc-results .shipment-number")).to_have_count(0)
    page.locator("[data-rc-count=document]").click()
    page.locator(".rc-filters [name=operation]").select_option("sold")
    expect(page.locator(".rc-filters [name=operation]")).to_have_value("sold")
    expect(page.locator(".rc-results .shipment-number")).to_have_text(NUMBER)
    page.locator(".rc-period [name=basis]").select_option("report")
    counter("document", 0)
    page.get_by_role("link", name="Все даты").click()
    counter("document", 1)
    page.locator(".rc-period [name=since]").fill("2025-12-02")
    counter("missing", 0)
    page.locator(".rc [name=account_id]:is(select)").select_option(str(other))
    counter("all", 0)
    expect(page.locator(".rc-period [name=since]")).to_have_value("2025-12-02")
    expect(page.locator(".rc-period [name=basis]")).to_have_value("report")
    assert len(remote.calls) == calls and not remote.return_calls


def test_filtered_total_precedes_pagination_and_cabinet_scope(service, setup_orders, owner):
    _, _, connections, account, _ = setup_orders
    other = connections.create(owner, "Second", "4321", SecretStr("synthetic-key"))
    data = report([(f"0001-02-{i}", SKU, 1, None) for i in range(51)])
    service.upload(owner, account, data)
    service.upload(owner, other, report([(NUMBER, SKU, 1, 1)]))
    filtered = service.listing(
        owner,
        account,
        basis="report",
        since=date(2025, 12, 2),
        until=date(2025, 12, 2),
        page=2,
        tab="report_only",
    )
    assert len(filtered["rows"]) == 1 and filtered["pages"] == 2
    assert filtered["counts"] == dict(all=51, sold=51, returned=0, both=0, missing=0, report_only=51)
    last = service.listing(owner, account, operation="report_only", tab="document", page=2)
    assert last["tab_counts"] == dict(all=51, document=51, missing=0)
    assert len(last["rows"]) == 1 and last["pages"] == 2
    with pytest.raises(DomainError):
        service.listing(owner, account, operation="invalid")
    none = service.listing(owner, account, basis="report", until=date(2025, 12, 1), page=2)
    assert none["page"] == 1 and not any(none["counts"].values())


def test_order_cleanup_keeps_reports_labels_other_cabinets_and_live_orders(service, workspace, owner, db):
    _, account, other, remote = workspace
    original = counts(db)
    assert any(original.values())
    service.upload(owner, account, report([(NUMBER, SKU, 1, 1)]))
    sale = service.listing(owner, account)["rows"][0]["products"][0]["sales"][0]
    service.edit_status(owner, account, sale["version"], "sale", "Сверено", "green")
    remote.postings = [
        posting(NUMBER, in_process_at="2025-10-26T21:00:00Z"),
        posting(OTHER, in_process_at="2025-10-27T20:59:59Z"),
        posting("000001-0001-3", in_process_at="2025-10-27T21:00:00Z"),
    ]
    for cabinet in (account, other):
        service.request(owner, cabinet, DAY, date(2025, 10, 28))
        service.perform(Queue(db).claim())
    calls = len(remote.calls)
    view = service.preview_clear_orders(owner, account, DAY, DAY)
    assert view["period"]["count"] == 2 and view["all"]["count"] == 3
    with pytest.raises(Conflict):
        service.clear_orders(owner, other, "all", view["all"]["digest"])
    with pytest.raises(Conflict):
        service.clear_orders(owner, account, "all", view["period"]["digest"])
    assert service.clear_orders(owner, account, "period", view["period"]["digest"], DAY, DAY) == 2
    result = service.listing(owner, account)
    assert result["order_count"] == 1
    assert result["counts"] == dict(all=2, both=1, returned=0, sold=0, missing=1, report_only=1)
    assert result["rows"][0]["number"] == "000001-0001-3"
    with pytest.raises(Conflict):
        service.clear_orders(owner, account, "all", view["all"]["digest"])
    remaining = service.preview_clear_orders(owner, account)
    assert service.clear_orders(owner, account, "all", remaining["all"]["digest"]) == 1
    result = service.listing(owner, account)
    assert result["order_count"] == 0 and result["counts"]["all"] == 1
    assert result["rows"][0]["state"] is None
    assert result["rows"][0]["products"][0]["sales"][0]["label"] == "Сверено"
    assert service.listing(owner, other)["order_count"] == 3
    assert counts(db) == original and len(remote.calls) == calls
    with db.transaction() as tx:
        events = tx.scalars(select(AuditEvent).where(AuditEvent.kind == "reconciliation_orders_cleared"))
        assert {(e.actor_id, e.details["scope"], e.details["items"]) for e in events} == {
            (owner.id, "period", 2),
            (owner.id, "all", 1),
        }
    service.request(owner, account, DAY, date(2025, 10, 28))
    service.perform(Queue(db).claim())
    assert service.listing(owner, account)["counts"]["report_only"] == 0


def test_clear_orders_requires_fresh_confirmation_and_idle_sync(service, setup_orders, owner, db, client):
    _, _, _, account, remote = setup_orders
    client.app.state.reconciliation = service
    login(client)
    csrf = client.get("/api/v2/me").json()["csrf"]
    query = {"account_id": str(account)}
    endpoint = API + "/clear-orders"
    remote.postings = [posting(NUMBER, in_process_at="2025-10-27T12:00:00Z")]
    service.request(owner, account, DAY, DAY)
    service.perform(Queue(db).claim())
    data = client.get(endpoint + "/preview", params=query).json()
    form = dict(query, csrf=csrf, digest=data["all"]["digest"], scope="all")
    assert client.post(endpoint, data=dict(form, csrf="bad")).status_code == 403
    assert client.post(endpoint, data=dict(form, scope="period")).status_code == 400
    assert client.post(endpoint, data=dict(form, scope="period", since=str(DAY))).status_code == 400
    assert client.post(endpoint, data=dict(form, since=str(DAY), until=str(DAY))).status_code == 400
    assert client.post(endpoint, data=dict(form, scope="invalid")).status_code == 400
    assert client.get(endpoint + "/preview", params=dict(query, until=str(DAY))).status_code == 400
    service.request(owner, account, DAY, DAY)
    assert client.get(endpoint + "/preview", params=query).status_code == 409
    assert client.post(endpoint, data=form).status_code == 409
    remote.postings = [posting(NUMBER, status="delivered", in_process_at="2025-10-27T12:00:00Z")]
    service.perform(Queue(db).claim())
    assert client.post(endpoint, data=form).status_code == 409
    assert service.listing(owner, account)["order_count"] == 1
    form["digest"] = client.get(endpoint + "/preview", params=query).json()["all"]["digest"]
    assert client.post(endpoint, data=form).json() == {"removed": 1}
    assert client.post(endpoint, data=form).status_code == 409


def test_clear_orders_dialog_in_browser(order_page, workspace, client, service, owner, db):
    _, account, _, remote = workspace
    client.app.state.reconciliation = service
    service.upload(owner, account, report([(NUMBER, SKU, 1, None)]))
    remote.postings = [
        posting(NUMBER, in_process_at="2025-10-27T12:00:00Z"),
        posting(OTHER, in_process_at="2025-10-28T12:00:00Z"),
    ]
    service.request(owner, account, DAY, date(2025, 10, 28))
    service.perform(Queue(db).claim())
    calls = len(remote.calls)
    page = order_page
    page.goto(f"http://testserver{PAGE}?account_id={account}")
    trigger = page.locator("[data-open-clear-orders]")
    dialog = page.locator("dialog[data-clear-orders]")
    submit = dialog.locator("button[type=submit]")
    page.locator("[data-load-orders] input[name=until]").fill(str(DAY))
    trigger.click()
    expect(dialog.locator("[data-period-count]")).to_have_text("1")
    expect(dialog.locator("[data-total-count]")).to_have_text("2")
    expect(dialog.locator("[value=period]")).to_be_checked()
    dialog.locator("[data-dismiss]").click()
    expect(page.locator("[data-order-count]")).to_have_text("2")
    trigger.click()
    submit.click()
    expect(page.locator("[data-order-count]")).to_have_text("1")
    expect(page.locator("[data-rc-count=document]")).to_have_text("1")
    page.set_viewport_size({"width": 390, "height": 844})
    for field in ["since", "until"]:
        page.locator(f"[data-load-orders] input[name={field}]").fill("")
    trigger.click()
    expect(dialog).to_be_visible()
    expect(submit).to_be_disabled()
    dialog.locator("[value=all]").check()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    submit.click()
    expect(trigger).to_be_disabled()
    expect(page.locator("[data-order-count]")).to_have_text("0")
    expect(page.locator(".rc-results")).to_contain_text("Нет в загруженных заказах")
    expect(page.locator(".rc-results")).to_contain_text("Реализован")
    assert len(remote.calls) == calls


def test_manual_marks_follow_sku_and_never_replace_ozon_or_excel(service, workspace, owner, db, client):
    _, account, other, remote = workspace
    client.app.state.reconciliation = service
    remote.postings = [posting(NUMBER, in_process_at="2025-10-27T08:00:00Z")]
    for cabinet in (account, other):
        service.request(owner, cabinet, DAY, DAY)
        service.perform(Queue(db).claim())
    calls = len(remote.calls)
    before = counts(db)
    form = dict(
        csrf=client.get("/api/v2/me").json()["csrf"],
        account_id=str(account),
        posting=NUMBER,
        sku=SKU,
        kind="sale",
        label="Оплачено отдельно",
        color="blue",
    )

    def save(**changes):
        return client.post(API + "/status", data={**form, **changes}).status_code

    def view(**filters):
        return service.listing(owner, account, **filters)

    def product():
        return next(p for p in view()["rows"][0]["products"] if p["sku"] == SKU)

    assert save(csrf="wrong") == 403
    assert save(sku="nonexistent") == 409
    assert save(posting="nonexistent") == 409
    assert save(sku="") == 400
    assert save(color="bad") == 400
    assert save(label="   ") == 400
    assert save(reset="true") == 409
    assert save() == 200
    assert save() == 409
    assert view(tab="missing")["rows"] == []
    assert view(tab="document", q="оплачено", since=DAY, until=DAY)["tab_counts"] == dict(
        all=1, document=1, missing=0
    )
    assert view(operation="sold")["rows"][0]["number"] == NUMBER
    assert view(basis="report", since=DAY, until=DAY)["tab_counts"]["document"] == 1
    assert view(basis="report", since=date(2025, 10, 28))["tab_counts"]["all"] == 0
    assert service.listing(owner, other)["tab_counts"] == dict(all=1, document=0, missing=1)
    first = product()["sales"][0]
    assert first["manual"] and first["color"] == "blue" and product()["sold"] == 0
    assert save(version=str(first["version"]), account_id=str(other)) == 409
    assert save(version=str(first["version"]), label="Подтверждено") == 200
    assert save(version=str(first["version"]), reset="true") == 409
    assert save(kind="return", sku="6225436164", label="Возврат проверен", color="red") == 200
    assert view(operation="both")["tab_counts"] == dict(all=1, document=1, missing=0)
    assert not view(operation="sold")["rows"]
    assert not product()["returns"]
    assert view()["reports"] == []
    data = report([(NUMBER, SKU, 1, None)], 10, "100")
    service.upload(owner, account, data)
    official, manual = product()["sales"]
    assert official["number"] == "100" and official["quantity"] == 1 and not official["label"]
    assert manual["manual"] and manual["label"] == "Подтверждено"
    assert view(report="100", operation="both")["tab_counts"]["document"] == 1
    assert save(version=str(manual["version"]), reset="true") == 200
    assert product()["sales"] == [official]
    service.clear(owner, account, "100", sha256(data).hexdigest())
    assert view(operation="returned")["tab_counts"]["document"] == 1
    assert counts(db) == before and len(remote.calls) == calls
    remote.postings[0]["products"] = remote.postings[0]["products"][:1]
    service.request(owner, account, DAY, DAY)
    service.perform(Queue(db).claim())
    assert view()["tab_counts"] == dict(all=1, document=0, missing=1)
    assert not view(q="Возврат проверен")["rows"]


def test_document_tabs_and_manual_status_in_browser(order_page, workspace, client, service, owner, db):
    _, account, _, remote = workspace
    client.app.state.reconciliation = service
    service.upload(owner, account, report([(NUMBER, SKU, 1, None)]))
    remote.postings = [posting(OTHER, in_process_at="2025-10-27T08:00:00Z")]
    service.request(owner, account, DAY, DAY)
    service.perform(Queue(db).claim())
    calls = len(remote.calls)
    page = order_page
    page.goto(f"http://testserver{PAGE}?account_id={account}&tab=missing")
    tabs = page.locator(".rc .tabs .tab")
    expect(tabs).to_have_text(["Все 2", "Есть в документе 1", "Нет в документе 1"])
    expect(page.locator(".rc-results [data-edit-status]")).to_have_count(4)
    pencil = page.locator(f'[data-posting="{OTHER}"][data-sku="{SKU}"][data-edit-status=return]')
    pencil.click()
    editor = page.locator("dialog[data-status-editor]")
    expect(editor.locator("[name=label]")).to_have_value("")
    expect(editor.locator("[data-default-status]")).to_be_hidden()
    editor.locator("[name=label]").fill("Удержание")
    editor.locator("[value=blue]").check()
    editor.locator("button.primary").click()
    expect(tabs).to_have_text(["Все 2", "Есть в документе 2", "Нет в документе 0"])
    expect(page.locator(".rc-results .shipment-number")).to_have_count(0)
    tabs.nth(1).click()
    expect(page.locator(".rc-results .badge.accent")).to_have_text("Удержание")
    expect(page.locator(".rc-results time")).to_have_count(1)
    operation = page.locator(".rc-filters [name=operation]")
    operation.select_option("returned")
    expect(tabs).to_have_text(["Все 1", "Есть в документе 1", "Нет в документе 0"])
    expect(page.locator(".rc-results .shipment-number")).to_have_text(OTHER)
    pencil.click()
    expect(editor.locator("[name=label]")).to_have_value("Удержание")
    editor.get_by_role("button", name="Снять ручную отметку").click()
    expect(tabs).to_have_text(["Все 0", "Есть в документе 0", "Нет в документе 0"])
    operation.select_option("all")
    expect(tabs).to_have_text(["Все 2", "Есть в документе 1", "Нет в документе 1"])
    expect(page.locator(".rc-results .shipment-number")).to_have_text(NUMBER)
    page.locator("[data-edit-status=return]").click()
    editor.locator("[name=label]").fill("Уточнить возврат")
    editor.locator("button.primary").click()
    expect(page.locator(".rc-results .badge.err")).to_have_text("Уточнить возврат")
    expect(page.locator(".rc-results time")).to_have_text("02.12.2025")
    operation.select_option("both")
    expect(page.locator(".rc-results .shipment-number")).to_have_text(NUMBER)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert len(remote.calls) == calls
