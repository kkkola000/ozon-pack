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


@pytest.fixture
def nav_page(page, navigation):
    return page[0]


def test_navigation_shows_global_counts_and_refreshes_without_touching_scanner(
    nav_page, operations, owner, db
):
    records = pickups(operations, owner)
    page = nav_page
    page.goto("http://testserver/pack?q=missing")
    counts = {key: page.locator(f'[data-nav-count="{key}"]') for key in ("pack", "orders", "returns")}
    for badge in counts.values():
        expect(badge).to_have_text("1")
        expect(badge).to_be_visible()
    scanner = page.locator("#assembly-home-code")
    scanner.fill("unfinished-scan")
    scanner.focus()
    with db.transaction() as tx:
        tx.scalar(select(Shipment)).state = "delivered"
        tx.get(ReturnRecord, UUID(records[0]["id"])).state = "received"
    page.evaluate(
        "document.querySelector('[data-assembly]').dispatchEvent(new Event('assembly-board-change'))"
    )
    for badge in counts.values():
        expect(badge).to_have_text("0")
    expect(scanner).to_have_value("unfinished-scan")
    expect(scanner).to_be_focused()
    page.goto("http://testserver/products")
    expect(page.locator('[data-nav-count="pack"]')).to_have_text("0")
    expect(page.locator('[data-nav-count="returns"]')).to_have_text("0")


@pytest.mark.parametrize("width", [1440, 1024, 390])
def test_badges_are_centered_and_navigation_stays_inside_viewport(nav_page, width):
    page = nav_page
    page.set_viewport_size({"width": width, "height": 900})
    page.route(
        "**/api/v2/navigation/counts",
        lambda route: route.fulfill(json={"pack": 12, "orders": 12345, "returns": 0}),
    )
    page.goto("http://testserver/products")
    expect(page.locator('[data-nav-count="orders"]')).to_have_text("12345")
    geometry = page.locator("[data-nav-count]").evaluate_all("""badges => badges.map(e => {
      const b=e.getBoundingClientRect(), link=e.closest('a').getBoundingClientRect();
      return {aligned:Math.abs((b.top+b.bottom-link.top-link.bottom)/2)<2,
        height:b.height, flex:getComputedStyle(e).alignItems};
    })""")
    assert all(v["aligned"] and v["height"] >= 20 and v["flex"] == "center" for v in geometry)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    Path("/tmp/pack-nav-review").mkdir(exist_ok=True)
    page.screenshot(path=f"/tmp/pack-nav-review/navigation-{width}.png", full_page=True)


def test_errors_keep_last_counts_and_expired_login_hides_them(nav_page):
    page = nav_page
    mode = {"value": "ok"}

    def response(route):
        if mode["value"] == "ok":
            route.fulfill(json={"pack": 4, "orders": 9, "returns": 2})
        elif mode["value"] == "bad":
            route.fulfill(json={"pack": -1, "orders": 0, "returns": 0})
        else:
            route.fulfill(status=int(mode["value"]), json={"detail": "unavailable"})

    page.route("**/api/v2/navigation/counts", response)
    page.goto("http://testserver/products")
    badge = page.locator('[data-nav-count="orders"]')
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
