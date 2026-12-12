"""Navigation badge updates do not rebuild the page, steal scan focus or invent zeroes."""

from pathlib import Path
from uuid import UUID

import pytest
from conftest import PASSWORD
from playwright.sync_api import expect
from sqlalchemy import select
from test_instance_data import pipeline as pipeline  # noqa: F401
from test_navigation_counts import navigation as navigation  # noqa: F401
from test_navigation_counts import pickups
from test_operations import operations as operations  # noqa: F401
from test_operations_browser import page as page  # noqa: F401
from test_readiness import ready_pipeline as ready_pipeline  # noqa: F401

from pack_v2.modules.orders.models import Shipment
from pack_v2.modules.returns.models import ReturnRecord

RED = "rgb(189, 60, 60)"
BLUE = "rgb(40, 100, 219)"
GREEN = "rgb(36, 112, 71)"


@pytest.fixture
def nav_page(page, navigation):
    return page[0]


def test_navigation_shows_global_counts_and_refreshes_without_touching_scanner(
    nav_page, operations, owner, db
):
    records = pickups(operations, owner)
    page = nav_page
    page.goto("http://testserver/pack?q=missing")
    initial = {"pack": "1", "orders_awaiting_assembly": "1", "orders_awaiting_dispatch": "0", "returns": "1"}
    counts = {key: page.locator(f'[data-nav-count="{key}"]') for key in initial}
    for key, badge in counts.items():
        expect(badge).to_have_text(initial[key])
        expect(badge).to_be_visible()
    status = page.locator("[data-open-shipment] .shipment-status")
    expect(status).to_have_text("Ожидает сборки")
    expect(status).to_have_css("background-color", RED)
    scanner = page.locator("#assembly-home-code")
    scanner.fill("unfinished-scan")
    scanner.focus()
    changed = "document.querySelector('[data-assembly]').dispatchEvent(new Event('assembly-board-change'))"
    with db.transaction() as tx:
        tx.scalar(select(Shipment)).state = "awaiting_dispatch"
    page.evaluate(changed)
    expect(counts["orders_awaiting_assembly"]).to_have_text("0")
    expect(counts["orders_awaiting_dispatch"]).to_have_text("1")
    expect(status).to_have_text("Ожидает отгрузки")
    expect(status).to_have_css("background-color", BLUE)
    with db.transaction() as tx:
        tx.scalar(select(Shipment)).state = "delivered"
        tx.get(ReturnRecord, UUID(records[0]["id"])).state = "received"
    page.evaluate(changed)
    for badge in counts.values():
        expect(badge).to_have_text("0")
    expect(scanner).to_have_value("unfinished-scan")
    expect(scanner).to_be_focused()
    page.goto("http://testserver/orders?state=all")
    delivered = page.locator(".orders-table .shipment-status")
    expect(delivered).to_have_text("Доставлен")
    expect(delivered).to_have_css("background-color", GREEN)


@pytest.mark.parametrize("width", [1440, 1024, 390])
def test_badges_are_centered_and_navigation_stays_inside_viewport(nav_page, width):
    page = nav_page
    page.set_viewport_size({"width": width, "height": 900})
    page.route(
        "**/api/v2/navigation/counts",
        lambda route: route.fulfill(
            json={"pack": 12, "orders_awaiting_assembly": 12345, "orders_awaiting_dispatch": 6, "returns": 0}
        ),
    )
    page.goto("http://testserver/orders")
    if width <= 700:
        page.get_by_role("button", name="Меню", exact=True).click()
    for key, count, color in (
        ("pack", "12", GREEN),
        ("orders_awaiting_assembly", "12345", RED),
        ("orders_awaiting_dispatch", "6", BLUE),
        ("returns", "0", GREEN),
    ):
        badge = page.locator(f'[data-nav-count="{key}"]')
        expect(badge).to_have_text(count)
        expect(badge).to_have_css("background-color", color)
    expect(page.locator('[data-nav-count="orders_awaiting_assembly"]')).to_have_attribute(
        "aria-label", "Ожидают сборки: 12345"
    )
    expect(page.locator('[data-nav-count="orders_awaiting_dispatch"]')).to_have_attribute(
        "aria-label", "Ожидают отгрузки: 6"
    )
    expect(page.locator('[data-order-state-count="awaiting_assembly"]')).to_have_css("background-color", RED)
    expect(page.locator('[data-order-state-count="awaiting_dispatch"]')).to_have_css("background-color", BLUE)
    geometry = page.locator("[data-nav-count]").evaluate_all("""badges => badges.map(e => {
      const b=e.getBoundingClientRect(), link=e.closest('a');
      const rect=link.getBoundingClientRect(), font=getComputedStyle(link);
      const metrics=document.createElement('canvas').getContext('2d');
      metrics.font=`${font.fontWeight} ${font.fontSize} ${font.fontFamily}`;
      const capitalHeight=metrics.measureText('H').actualBoundingBoxAscent;
      return {aligned:Math.abs((b.top+b.bottom-rect.top-rect.bottom)/2)<2,
        capitalSized:Math.abs(b.height-capitalHeight)<1.5, flex:getComputedStyle(e).alignItems};
    })""")
    assert all(v["aligned"] and v["capitalSized"] and v["flex"] == "center" for v in geometry)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    Path("/tmp/pack-nav-review").mkdir(exist_ok=True)
    page.screenshot(path=f"/tmp/pack-nav-review/navigation-{width}.png", full_page=True)


def test_errors_keep_last_counts_and_expired_login_hides_them(nav_page):
    page = nav_page
    mode = {"value": "ok"}

    def response(route):
        if mode["value"] == "ok":
            route.fulfill(
                json={"pack": 4, "orders_awaiting_assembly": 9, "orders_awaiting_dispatch": 3, "returns": 2}
            )
        elif mode["value"] == "bad":
            route.fulfill(
                json={"pack": -1, "orders_awaiting_assembly": 0, "orders_awaiting_dispatch": 0, "returns": 0}
            )
        else:
            route.fulfill(status=int(mode["value"]), json={"detail": "unavailable"})

    page.route("**/api/v2/navigation/counts", response)
    page.goto("http://testserver/products")
    badge = page.locator('[data-nav-count="orders_awaiting_assembly"]')
    expect(badge).to_have_text("9")
    for next_mode in ("503", "bad"):
        mode["value"] = next_mode
        with page.expect_response("**/api/v2/navigation/counts"):
            page.evaluate("window.PackNavigation.refresh()")
        expect(badge).to_have_text("9")
    mode["value"] = "401"
    page.evaluate("window.PackNavigation.refresh()")
    expect(page.locator("[data-nav-count]:visible")).to_have_count(0)


def test_packer_does_not_receive_badges_for_hidden_sections(nav_page, client, owner, identity):
    identity.create_user(owner, "nav-packer", PASSWORD, "packer", frozenset({"pack"}))
    from conftest import login

    client.cookies.clear()
    login(client, "nav-packer")
    page = nav_page
    page.goto("http://testserver/pack")
    expect(page.locator("[data-nav-count]")).to_have_count(1)
    expect(page.locator('[data-nav-count="pack"]')).to_have_text("1")
