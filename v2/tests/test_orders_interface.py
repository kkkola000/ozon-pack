"""Order tabs/counts share the list filters; OS-independent pickers preserve form values."""

import re
import shutil
from copy import deepcopy
from datetime import UTC, date, datetime
from urllib.parse import parse_qs, urlparse

import pytest
from conftest import PASSWORD, login
from playwright.sync_api import expect, sync_playwright
from pydantic import SecretStr
from sqlalchemy import select
from test_orders import execute, posting
from test_orders import setup_orders as setup_orders  # noqa: F401

from pack_v2.modules.orders.models import Shipment, ShipmentRef


@pytest.fixture
def workspace(setup_orders, owner, client, db, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 12, 12, tzinfo=tz)

    monkeypatch.setattr("pack_v2.modules.orders.api.datetime", Clock)
    orders, catalog, connections, account, remote = setup_orders
    client.app.state.orders, client.app.state.catalog, client.app.state.connections = (
        orders,
        catalog,
        connections,
    )
    execute(catalog, owner, account, db)
    remote.postings = []
    for n, (status, started) in enumerate(
        [
            ("awaiting_packaging", "2026-12-07T21:00:00Z"),
            ("awaiting_packaging", "2026-12-07T20:59:59Z"),
            ("awaiting_deliver", "2026-12-08T20:59:59Z"),
            ("awaiting_deliver", "2026-12-08T21:00:00Z"),
            ("delivered", "2026-12-08T12:00:00Z"),
            ("awaiting_packaging", "2026-12-08T12:00:00Z"),
        ]
    ):
        number = f"1100000{n}-0001-1"
        raw = posting(
            number,
            order_id=11000000 + n,
            order_number=f"1100000{n}-0001",
            status=status,
            in_process_at=started,
            scanit=f"ii-test-{n}",
            parent_posting_number="",
            related_postings={"related_posting_numbers": []},
            barcodes={"upper_barcode": number, "lower_barcode": f"ii-test-{n}"},
        )
        remote.postings.append(raw)
    remote.details_by_number = {p["posting_number"]: deepcopy(p) for p in remote.postings}
    execute(orders, owner, account, db)
    with db.transaction() as tx:
        reviewed = tx.scalar(select(Shipment).join(ShipmentRef).where(ShipmentRef.value == "11000005-0001-1"))
        reviewed.needs_review = True
    other = connections.create(owner, "Другой кабинет", "000124", SecretStr("synthetic-other-key"))
    remote.postings = [
        posting(
            "22000000-0001-1",
            order_id=22000000,
            order_number="22000000-0001",
            in_process_at="2026-12-08T12:00:00Z",
            scanit="ii-other",
        )
    ]
    remote.details_by_number.update({p["posting_number"]: deepcopy(p) for p in remote.postings})
    execute(orders, owner, other, db)
    login(client)
    return orders, account, other, remote


def test_default_tab_counts_and_api_default_remain_independent(workspace, client):
    orders, account, other, remote = workspace
    calls = len(remote.calls)
    response = client.get("/orders")
    assert response.status_code == 200
    assert 'name="since" aria-label="Дата с" value="2026-12-06"' in response.text
    assert 'name="until" aria-label="Дата по" value="2026-12-12"' in response.text
    assert re.search(r'aria-current="page">Ожидает сборки', response.text)
    assert 'data-order-state-count="awaiting_assembly">3<' in response.text
    assert 'data-order-state-count="awaiting_dispatch">2<' in response.text
    assert response.text.count("data-order-state-count=") == 2
    assert 'data-order-state-count="all"' not in response.text
    assert "data-shipment-id=" in response.text and "11000002-0001-1</a>" not in response.text
    assert client.get("/api/v2/orders").json()["total"] == 7
    assert client.get("/orders?state=all").text.count("data-shipment-id=") == 7
    assert client.get("/orders?state=review").text.count("data-shipment-id=") == 1
    assert client.get("/orders?state=split").status_code == 200
    assert len(remote.calls) == calls


def test_default_week_excludes_previous_moscow_day_until_period_is_changed(workspace, client, db):
    _, _, _, remote = workspace
    calls = len(remote.calls)
    with db.transaction() as tx:
        older = tx.scalar(select(Shipment).join(ShipmentRef).where(ShipmentRef.value == "11000000-0001-1"))
        older.processing_started_at = datetime(2026, 12, 5, 20, 59, 59, tzinfo=UTC)
    assert client.get("/api/v2/orders").json()["total"] == 6
    text = client.get("/orders").text
    assert "11000000-0001-1</a>" not in text
    assert 'data-order-state-count="awaiting_assembly">2<' in text
    period = {"since": "2026-12-05", "until": "2026-12-05"}
    assert "11000000-0001-1</a>" in client.get("/orders", params=period).text
    assert client.get("/api/v2/orders", params=period).json()["total"] == 1
    assert len(remote.calls) == calls


def test_dates_counts_and_search_use_the_same_moscow_boundaries(workspace, owner, client):
    orders, account, other, remote = workspace
    filters = {"account_id": account, "since": date(2026, 12, 8), "until": date(2026, 12, 8)}
    assert orders.shipment_counts(owner, **filters) == {"awaiting_assembly": 1, "awaiting_dispatch": 1}
    assert orders.list_shipments(owner, **filters, state="awaiting_assembly").total == 1
    assert orders.list_shipments(owner, **filters, state="awaiting_dispatch").total == 1
    assert orders.shipment_counts(owner, account_id=other) == {"awaiting_assembly": 1, "awaiting_dispatch": 0}
    response = client.get("/orders", params={**filters, "q": "ii-test-2", "state": "awaiting_dispatch"})
    assert response.status_code == 200
    assert 'data-order-state-count="awaiting_assembly">0<' in response.text
    assert 'data-order-state-count="awaiting_dispatch">1<' in response.text
    assert "11000002-0001-1</a>" in response.text
    assert "since=2026-12-08" in response.text and "until=2026-12-08" in response.text
    assert client.get("/orders?since=2026-12-09&until=2026-12-08").status_code == 400
    assert client.get("/orders?since=not-a-date").status_code == 422
    assert client.get("/api/v2/orders", params={**filters, "state": "awaiting_dispatch"}).json()["total"] == 1


def test_refresh_keeps_filters_and_counter_access_is_guarded(workspace, client, owner, identity):
    _, account, _, _ = workspace
    csrf = client.get("/api/v2/me").json()["csrf"]
    response = client.post(
        "/orders/sync",
        data={
            "csrf": csrf,
            "account_id": str(account),
            "state": "awaiting_dispatch",
            "q": "PF-M02",
            "since": "2026-12-08",
        },
    )
    params = parse_qs(urlparse(response.headers["location"]).query)
    assert params["state"] == ["awaiting_dispatch"] and params["since"] == ["2026-12-08"]
    assert params["q"] == ["PF-M02"] and params["account_id"] == [str(account)]
    identity.create_user(owner, "no-order-tabs", PASSWORD, "packer", frozenset({"pack"}))
    client.cookies.clear()
    login(client, "no-order-tabs")
    assert client.get("/orders").status_code == 403


@pytest.fixture
def order_page(workspace, client):
    if not shutil.which("chromium"):
        pytest.skip("System Chromium required")
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1440, "height": 1000}, locale="ru-RU")
        page.on("pageerror", lambda e: errors.append(str(e)))

        def request(route):
            req = route.request
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("http://testserver/**", request)
        page.route("https://**", lambda route: route.abort())
        yield page
        assert not errors
        browser.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_tabs_shared_picker_calendar_and_bulk_selection(order_page, workspace, width):
    page = order_page
    page.set_viewport_size({"width": width, "height": 844})
    page.goto("http://testserver/orders")
    expect(page.locator('.orders-tabs [aria-current="page"]')).to_contain_text("Ожидает сборки")
    expect(page.locator("[data-order-operations]")).to_be_hidden()
    expect(page.locator("[data-operation-select-all]")).to_be_visible()
    expect(page.locator(".orders-more")).to_have_count(0)
    page.locator(".orders-sync-details>summary").click()
    cards = [card.bounding_box() for card in page.locator(".sync-grid>.sync-card").all()]
    assert len(cards) == 2
    assert max(c["width"] for c in cards) - min(c["width"] for c in cards) < 1
    assert max(c["height"] for c in cards) - min(c["height"] for c in cards) < 1
    if width > 700:
        assert max(c["y"] for c in cards) - min(c["y"] for c in cards) < 1
    page.screenshot(path=f"/tmp/ozon-pack-v2-sync-aligned-{width}.png", full_page=True)
    page.locator(".orders-sync-details>summary").click()
    page.locator('select[name="account_id"]').click()
    popup = page.locator("#pack-control-picker")
    expect(popup).to_be_visible()
    page.screenshot(path=f"/tmp/ozon-pack-v2-orders-select-{width}.png", full_page=False)
    popup.get_by_role("option", name="ANEX", exact=True).click()
    expect(page).to_have_url(re.compile(r"account_id=" + str(workspace[1])))
    expect(page.locator('select[name="account_id"]')).to_have_value(str(workspace[1]))
    expect(page.locator("[data-shipment-id]")).to_have_count(2)
    expect(popup).to_be_hidden()
    field = page.get_by_label("Дата с", exact=True)
    field.fill("2026-12-08")
    expect(page).to_have_url(re.compile(r"since=2026-12-08"))
    expect(page.locator("[data-shipment-id]")).to_have_count(1)
    field.click()
    expect(popup).to_have_attribute("role", "dialog")
    page.screenshot(path=f"/tmp/ozon-pack-v2-orders-calendar-{width}.png", full_page=False)
    expect(popup.locator("[aria-pressed=true]")).to_have_attribute("data-date", "2026-12-08")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile(r"since=2026-12-09"))
    expect(field).to_have_value("2026-12-09")
    expect(page.locator("[data-shipment-id]")).to_have_count(0)
    field.click()
    popup.get_by_role("button", name="Очистить", exact=True).click()
    expect(page).to_have_url(re.compile(r"since=&"))
    expect(field).to_have_value("")
    expect(page.locator("[data-shipment-id]")).to_have_count(2)
    page.get_by_role("link", name=re.compile("^Ожидают отгрузки")).click()
    expect(page.locator(".orders-tabs [aria-current=page]")).to_contain_text("Ожидают отгрузки")
    expect(page.locator("[data-shipment-id]")).to_have_count(2)
    assert parse_qs(urlparse(page.url).query)["account_id"] == [str(workspace[1])]
    page.locator("[data-operation-select-all]").check()
    expect(page.locator("[data-operation-shipment]:checked")).to_have_count(2)
    expect(page.locator("[data-order-operations]")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path=f"/tmp/ozon-pack-v2-orders-tabs-{width}.png", full_page=True)
    page.locator(".orders-open a").first.click()
    expect(page.locator("h1.shipment-number")).to_be_visible()


def test_automatic_filters_preserve_context_and_wait_for_a_valid_period(order_page, workspace):
    page = order_page
    _, account, _, remote = workspace
    calls = len(remote.calls)
    page.goto("http://testserver/orders?state=awaiting_dispatch&q=PF-M02&page=2")
    page.locator('select[name="account_id"]').select_option(str(account))
    expect(page).to_have_url(re.compile(r"account_id=" + str(account)))
    params = parse_qs(urlparse(page.url).query)
    assert params["state"] == ["awaiting_dispatch"] and params["q"] == ["PF-M02"]
    assert "page" not in params
    expect(page.locator("[data-shipment-id]")).to_have_count(2)

    search = page.locator('.orders-filters input[name="q"]')
    url = page.url
    search.fill("ii-test-2")
    expect(page).to_have_url(re.compile(r"q=ii-test-2"))
    expect(page.locator("[data-shipment-id]")).to_have_count(1)
    expect(search).to_be_focused()
    search.fill("PF-M02")
    search.press("Enter")
    expect(page).to_have_url(url)
    expect(page.locator("[data-shipment-id]")).to_have_count(2)

    since, until = page.get_by_label("Дата с", exact=True), page.get_by_label("Дата по", exact=True)
    until.fill("2026-12-08")
    expect(page).to_have_url(re.compile(r"until=2026-12-08"))
    expect(page.locator("[data-shipment-id]")).to_have_count(1)
    url = page.url
    since.fill("2026-12-09")
    expect(until).to_have_js_property(
        "validationMessage", "Дата окончания периода не может быть раньше даты начала."
    )
    page.locator(".orders-filters").get_by_role("button", name="Найти", exact=True).click()
    expect(page).to_have_url(url)
    expect(since).to_have_value("2026-12-09")
    until.click()
    page.locator('#pack-control-picker [data-date="2026-12-09"]').click()
    expect(page).to_have_url(re.compile(r"until=2026-12-09"))
    expect(page.locator("[data-shipment-id]")).to_have_count(1)
    expect(page.locator(".shipment-number")).to_have_text("11000003-0001-1")
    expect(page.locator('[data-order-state-count="awaiting_dispatch"]')).to_have_text("1")
    params = parse_qs(urlparse(page.url).query)
    assert params["since"] == params["until"] == ["2026-12-09"]
    assert params["account_id"] == [str(account)] and params["q"] == ["PF-M02"]
    page.locator('select[name="account_id"]').select_option("")
    expect(page).to_have_url(re.compile(r"account_id=&"))
    assert parse_qs(urlparse(page.url).query)["state"] == ["awaiting_dispatch"]
    assert len(remote.calls) == calls


def test_custom_select_inside_native_dialog_preserves_keyboard_and_value(order_page):
    page = order_page
    page.goto("http://testserver/settings?tab=staff")
    page.get_by_role("button", name="Добавить сотрудника", exact=True).click()
    dialog = page.locator("[data-staff-dialog]")
    dialog.get_by_label("Роль", exact=True).click()
    popup = page.locator("#pack-control-picker")
    expect(popup).to_be_visible()
    assert popup.evaluate('e => !!e.closest("dialog[open]")')
    page.keyboard.press("Home")
    page.keyboard.press("End")
    page.keyboard.press("Enter")
    expect(popup).to_be_hidden()
    expect(dialog.get_by_label("Роль", exact=True)).to_have_value("packer")
    dialog.get_by_label("Роль", exact=True).click()
    page.keyboard.press("Escape")
    expect(popup).to_be_hidden()
    expect(dialog).to_be_visible()
