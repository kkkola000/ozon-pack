"""Actual scanner, cargo editor and original label controls with the existing design."""

import shutil
from uuid import UUID

import pytest
from conftest import capture_browser_print, login
from playwright.sync_api import expect, sync_playwright
from test_assembly import call
from test_yandex_fulfillment import flow as flow
from test_yandex_fulfillment import opened, until
from yandex_remote import BARCODE, GTD, ORDER, mark


@pytest.fixture
def browser_page(flow, client):
    assembly, data, _, _, printing = flow
    for name, value in {
        "assembly": assembly,
        "connections": assembly.connections,
        "catalog": assembly.orders.catalog,
        "orders": assembly.orders,
        "instance_data": data,
        "documents": assembly.documents,
        "readiness": assembly.readiness,
        "sticker_archive": printing.archive,
        "printing": printing,
    }.items():
        setattr(client.app.state, name, value)
    login(client)
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1360, "height": 960})
        capture_browser_print(page)
        page.on("pageerror", lambda error: errors.append(str(error)))

        def request(route):
            req = route.request
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("http://testserver/**", request)
        page.route("https://**", lambda route: route.abort())
        yield page, errors
        browser.close()


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
def test_yandex_scanner_gtd_status_ready_and_archive(flow, owner, browser_page):
    page, errors = browser_page
    session = opened(flow, owner)
    page.goto("http://testserver/pack")
    expect(page.locator("[data-assembly-account]")).to_contain_text("Яндекс Маркет")
    expect(page.get_by_role("checkbox", name="Не указывать")).to_have_count(0)
    expect(page.get_by_role("button", name="Добавить грузоместо", exact=True)).to_be_visible()
    scanner = page.locator("#assembly-code")
    scanner.fill(BARCODE)
    scanner.press("Enter")
    expect(page.locator("[data-assembly-count]")).to_have_text("1 из 1")
    gtd = page.locator("[data-gtd-unit]")
    gtd.fill(GTD)
    gtd.press("Enter")
    expect(page.locator("[data-assembly-message]")).to_have_text("ГТД сохранена")
    scanner.fill(mark())
    scanner.press("Enter")
    expect(page.locator("[data-assembly-message]")).to_have_text("Проверяем данные экземпляров на площадке")
    session = until(flow, owner, session, lambda s: s["data"]["can_verify"])
    expect(page.locator(".assembly-mark.accepted")).to_have_text("М", timeout=12000)
    expect(page.get_by_text("Проверка успешно пройдена.", exact=True)).to_be_visible()
    expect(page.locator(".assembly-gtd .access-ok")).to_have_text("ГТД принята Яндекс Маркетом")
    expect(page.locator("[data-assembly-message]")).to_contain_text("Яндекс Маркет обрабатывает сборку")
    session = until(
        flow,
        owner,
        session,
        lambda s: (
            s["readiness"]
            and s["readiness"]["status"] == "accepted"
            and any(label["status"] == "ready" for label in s["labels"])
        ),
    )
    expect(page.locator("[data-assembly-message]")).to_contain_text("Наклейте", timeout=12000)
    assert flow[0].session(owner, UUID(session["id"]))["status"] == "scanning"
    scanner.fill(flow[2].raw["delivery"]["boxesLayout"][0]["barcode"])
    scanner.press("Enter")
    expect(page.locator("[data-assembly-message]")).to_contain_text("обрабатывает сборку")
    until(flow, owner, session, lambda s: s["status"] == "ready")
    expect(page.locator("[data-assembly-modal]")).to_be_hidden(timeout=12000)
    expect(page.locator("#assembly-home-code")).to_be_focused()
    assert not errors
    page.screenshot(path="/tmp/ozon-pack-v2-yandex-fulfillment.png", full_page=True)
    page.goto("http://testserver/reports/stickers")
    expect(page.get_by_role("button", name="Честный знак")).to_be_visible()
    expect(page.get_by_text(ORDER, exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Открыть PDF")).to_be_visible()
    assert not errors


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
def test_add_box_save_and_single_product_scan(flow, owner, browser_page):
    page, errors = browser_page
    flow[2].unmarked()
    session = opened(flow, owner)
    page.goto("http://testserver/pack")
    page.get_by_role("button", name="Добавить грузоместо", exact=True).click()
    expect(page.locator(".assembly-layout-group")).to_have_count(2)
    expect(page.get_by_role("button", name="Сохранить", exact=True)).to_be_visible()
    page.get_by_role("button", name="Сохранить", exact=True).click()
    expect(page.locator("[data-assembly-message]")).to_have_text("Проверяем данные экземпляров на площадке")
    session = until(
        flow,
        owner,
        session,
        lambda s: s["data"]["can_verify"],
    )
    assert not session["labels"]
    expect(page.get_by_role("button", name="Добавить грузоместо", exact=True)).to_be_visible(timeout=12000)
    scanner = page.locator("#assembly-code")
    scanner.fill(BARCODE)
    scanner.press("Enter")
    expect(page.locator("[data-assembly-count]")).to_have_text("1 из 1")
    session = until(flow, owner, session, lambda s: any(label["status"] == "ready" for label in s["labels"]))
    assert len(flow[4].plan(owner, UUID(session["id"]))["jobs"]) == 2
    assert not errors
    page.screenshot(path="/tmp/ozon-pack-v2-yandex-cargo.png", full_page=True)


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
@pytest.mark.parametrize("separate_products", [False, True])
def test_delete_yandex_box_keeps_all_goods(flow, owner, browser_page, separate_products):
    page, errors = browser_page
    assembly, _, remote, _, _ = flow
    if separate_products:
        remote.second()
    else:
        remote.unmarked()
    session = opened(flow, owner)
    units = [unit["id"] for unit in session["layout"]["units"]]
    boxes = [[units[0]], [units[-1]]]
    result = call(assembly, owner, session, "layout", boxes)
    assert result["ok"], result
    session = until(flow, owner, result["session"], lambda s: s["data"]["can_verify"])
    page.goto("http://testserver/pack")
    remove = page.get_by_role("button", name="Удалить грузоместо 2", exact=True)
    remove_first = page.get_by_role("button", name="Удалить грузоместо 1", exact=True)
    groups = page.locator(".assembly-layout-group")
    expect(groups).to_have_count(2)
    expect(remove_first).to_have_count(0)
    if separate_products:
        page.get_by_role("button", name="Добавить грузоместо", exact=True).click()
        first = groups.nth(0)
        second = groups.nth(1)
        first.locator(".assembly-layout-handle").press("Control+ArrowRight")
        expect(first.get_by_role("heading", name="Грузоместо 1")).to_be_visible()
        expect(first.locator("[data-layout-unit]")).to_have_count(0)
        expect(remove_first).to_have_count(0)
        save = page.get_by_role("button", name="Сохранить", exact=True)
        expect(save).to_be_disabled()
        second.locator(".assembly-layout-handle").first.press("Control+ArrowLeft")
        expect(first.locator("[data-layout-unit]")).to_have_count(1)
        expect(save).to_be_enabled()
        page.get_by_role("button", name="Отменить изменения", exact=True).click()
    remove.click()
    expect(groups).to_have_count(1)
    expect(groups.locator("[data-layout-unit]")).to_have_count(len(units))
    assert len(remote.raw["delivery"]["boxesLayout"]) == 2
    page.get_by_role("button", name="Отменить изменения", exact=True).click()
    expect(groups).to_have_count(2)
    remove.click()
    with page.expect_response(lambda response: response.url.endswith("/layout") and response.status == 200):
        page.get_by_role("button", name="Сохранить", exact=True).click()
    session = until(flow, owner, session, lambda s: s["data"]["can_verify"])

    assert len(session["layout"]["groups"]) == 1
    assert set(session["layout"]["groups"][0]) == set(units)
    new_boxes = remote.raw["delivery"]["boxesLayout"]
    assert len(new_boxes) == 1
    assert {entry["id"]: entry["fullCount"] for entry in new_boxes[0]["items"]} == {
        item["id"]: item["count"] for item in remote.raw["items"]
    }
    writes = [
        packet for method, path, packet, _ in remote.calls if method == "PUT" and path.endswith("/boxes")
    ]
    assert len(writes) == 2 and writes[-1]["allowRemove"] is False
    expect(page.locator("#assembly-code")).to_be_editable()
    expect(remove_first).to_have_count(0)
    assert not errors
