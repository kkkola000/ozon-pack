"""Exercise the actual refresh button, not only direct form/API requests."""

import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect
from sqlalchemy import select
from test_orders import posting
from test_orders import setup_orders as setup_orders
from test_orders_interface import order_page as order_page
from test_orders_interface import workspace as workspace

from pack_v2.cli import worker
from pack_v2.modules.orders.models import OrderSync


@pytest.mark.parametrize("visible_only", [False, True])
@pytest.mark.parametrize("width", [1440, 390])
def test_browser_button_enqueues_selected_period_and_worker_calls_provider(
    order_page, workspace, db, identity, visible_only, width
):
    page = order_page
    page.set_viewport_size({"width": width, "height": 844})
    orders, account, _, remote = workspace
    remote.postings = [
        posting(
            "33000000-0001-1",
            order_id=33000000,
            order_number="33000000-0001",
            in_process_at="2026-11-01T10:00:00Z",
        )
    ]
    remote.details_by_number.update({row["posting_number"]: row for row in remote.postings})
    selected = "2026-11-02" if visible_only else "2026-11-01"
    page.goto(f"http://testserver/orders?account_id={account}&since={selected}&until={selected}&q=PF-M02")
    if visible_only:
        # Restored/in-progress native field values can differ from the other form's hidden copies.
        page.locator('.orders-filters input[type="date"]').evaluate_all(
            "fields => fields.forEach(field => { field.value = '2026-11-01'; })"
        )
    expect(page.locator("[data-shipment-id]")).to_have_count(0)
    remote.calls.clear()
    with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/api/v2/orders/sync")) as sent:
        page.get_by_role("button", name="Обновить заказы", exact=True).click()
    assert sent.value.post_data_json == {
        "account_id": str(account),
        "since": "2026-11-01",
        "until": "2026-11-01",
    }
    notice = page.locator("[data-orders-refresh-notice]")
    expect(notice).to_contain_text("01.11.2026 — 01.11.2026")
    expect(notice).to_contain_text("ожидает фонового исполнителя")
    expect(page.get_by_role("button", name="Обновляем заказы…", exact=True)).to_be_disabled()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    with db.transaction() as tx:
        run = tx.scalar(select(OrderSync).where(OrderSync.mode == "period"))
        assert run is not None and run.status == "queued"
        assert run.since == datetime(2026, 10, 31, 21, tzinfo=UTC)
    # A newer background run must not hide the job returned by the button.
    orders.schedule(5)
    worker(db, identity, once=True, orders=orders, orders_minutes=0)
    calls = [body for path, body, _ in remote.calls if path.endswith("/fbs/list")]
    assert calls and calls[0]["filter"]["since"] == "2026-10-31T21:00:00.000Z"
    expect(page.locator("[data-shipment-id]")).to_have_count(1)
    expect(page.locator(".shipment-number")).to_have_text("33000000-0001-1")
    expect(page.get_by_role("button", name="Обновлено", exact=True)).to_be_visible()
    params = parse_qs(urlparse(page.url).query)
    assert params["since"] == params["until"] == ["2026-11-01"]
    assert params["q"] == ["PF-M02"] and params["state"] == ["awaiting_assembly"]


@pytest.mark.parametrize("status", [403, 409, 503])
def test_refresh_request_error_is_visible_and_button_can_be_retried(order_page, workspace, db, status):
    page = order_page
    page.goto("http://testserver/orders")
    page.route(
        "http://testserver/api/v2/orders/sync",
        lambda route: route.fulfill(status=status, json={"detail": "Тестовая причина отказа"}),
    )
    page.get_by_role("button", name="Обновить заказы", exact=True).click()
    expect(page.locator("[data-orders-refresh-notice]")).to_contain_text("Тестовая причина отказа")
    expect(page.get_by_role("button", name="Обновить заказы", exact=True)).to_be_enabled()
    with db.transaction() as tx:
        assert tx.scalar(select(OrderSync).where(OrderSync.mode.in_(("recent", "period")))) is None


def test_refresh_resumes_after_reload_and_shows_provider_failure(order_page, workspace, db, identity):
    page = order_page
    orders, account, _, remote = workspace
    page.goto(f"http://testserver/orders?account_id={account}&since=2026-11-01&until=2026-11-01")
    page.get_by_role("button", name="Обновить заказы", exact=True).click()
    notice = page.locator("[data-orders-refresh-notice]")
    expect(notice).to_contain_text("ожидает фонового исполнителя")
    page.reload()
    expect(notice).to_contain_text("ожидает фонового исполнителя")
    with db.transaction() as tx:
        assert len(list(tx.scalars(select(OrderSync).where(OrderSync.mode == "period")))) == 1
    remote.fbs_mode = "denied"
    worker(db, identity, once=True, orders=orders, orders_minutes=0)
    expect(notice).to_have_class(re.compile("access-error"))
    expect(page.get_by_role("button", name="Обновить заказы", exact=True)).to_be_enabled()
    expect(page.get_by_role("button", name="Обновлено", exact=True)).to_have_count(0)


def test_refresh_uses_current_fields_and_rejects_invalid_period_without_request(order_page, workspace, db):
    page = order_page
    page.goto("http://testserver/orders")
    page.locator('.orders-filters input[name="since"]').evaluate("field => { field.value = '2026-11-02'; }")
    page.locator('.orders-filters input[name="until"]').evaluate("field => { field.value = '2026-11-01'; }")
    page.get_by_role("button", name="Обновить заказы", exact=True).click()
    expect(page.get_by_label("Дата по", exact=True)).to_have_js_property(
        "validationMessage", "Дата окончания периода не может быть раньше даты начала."
    )
    expect(page.get_by_role("button", name="Обновить заказы", exact=True)).to_be_enabled()
    with db.transaction() as tx:
        assert tx.scalar(select(OrderSync).where(OrderSync.mode.in_(("recent", "period")))) is None


def test_old_worker_changing_the_period_is_reported_instead_of_false_success(
    order_page, workspace, db, identity
):
    page = order_page
    orders, account, _, remote = workspace
    page.goto(f"http://testserver/orders?account_id={account}&since=2026-11-01&until=2026-11-01")
    page.get_by_role("button", name="Обновить заказы", exact=True).click()
    notice = page.locator("[data-orders-refresh-notice]")
    expect(notice).to_contain_text("ожидает фонового исполнителя")

    def legacy_begin(tx, run):
        # a37 workers unconditionally overwrote the dates when starting a run.
        run.until = run.started_at
        run.since = run.until - timedelta(days=30)

    orders.sync.begin = legacy_begin
    remote.calls.clear()
    worker(db, identity, once=True, orders=orders, orders_minutes=0)
    calls = [body for path, body, _ in remote.calls if path.endswith("/fbs/list")]
    assert calls and calls[0]["filter"]["since"] != "2026-10-31T21:00:00.000Z"
    expect(notice).to_contain_text("Период задания не совпадает с выбранными датами")
    expect(page.get_by_role("button", name="Обновить заказы", exact=True)).to_be_enabled()
    expect(page.get_by_role("button", name="Обновлено", exact=True)).to_have_count(0)
