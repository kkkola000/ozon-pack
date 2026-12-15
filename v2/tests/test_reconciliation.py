"""Manual reconciliation is separate from warehouse orders, even for unmatched Excel rows."""

from dataclasses import replace
from datetime import date
from hashlib import sha256
from io import BytesIO

import pytest
from conftest import PASSWORD, login
from fastapi.testclient import TestClient
from openpyxl import Workbook
from playwright.sync_api import expect
from pydantic import SecretStr
from test_native_database import native_admin as native_admin
from test_orders import counts, execute, posting
from test_orders import setup_orders as setup_orders
from test_orders_interface import order_page as order_page
from test_orders_interface import workspace as workspace
from test_security_controls import limited_role as limited_role

from pack_v2.bootstrap.app import create_app
from pack_v2.cli import worker
from pack_v2.infrastructure.jobs import Queue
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
def service(setup_orders, db):
    _, catalog, connections, _, _ = setup_orders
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
    page.locator("[data-pick-day]").click()
    page.locator("[data-load-orders] button[type=submit]").click()
    expect(page.locator("[data-sync-summary]")).to_contain_text("В очереди")
    service.perform(Queue(db).claim())
    expect(page.locator("[data-sync-summary]")).to_contain_text("Загружено", timeout=10000)
    expect(page.locator(".rc-results")).to_contain_text("Доставлен")
    expect(page.locator(".rc-results time")).to_have_text(["02.11.2025"])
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


def test_staff_can_only_see_and_change_assigned_reports(service, setup_orders, limited_role, owner, identity):
    _, _, connections, allowed, _ = setup_orders
    other = connections.create(owner, "Hidden", "000333", SecretStr("test-key"))
    data = report([(OTHER, SKU, 1, 1)])
    service.upload(owner, other, data)
    identity.create_user(owner, "reconciler", PASSWORD, "packer", frozenset({"reports"}), [allowed])
    with TestClient(create_app(limited_role), follow_redirects=False) as c:
        login(c, "reconciler")
        html = c.get(PAGE)
        assert html.status_code == 200 and "Hidden" not in html.text and OTHER not in html.text
        assert c.get(PAGE, params={"account_id": str(other)}).status_code == 403
        csrf = c.get("/api/v2/me").json()["csrf"]
        form = dict(csrf=csrf, number="200", digest=sha256(data).hexdigest())
        assert c.post(API + "/clear", data=dict(form, account_id=str(other))).status_code == 403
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
