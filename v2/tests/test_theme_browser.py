"""Real-page geometry checks for the approved monochrome theme and portrait photos."""

import shutil
from pathlib import Path
from uuid import UUID

import pytest
from playwright.sync_api import expect, sync_playwright
from test_documents import labels as labels  # noqa: F401
from test_instance_data import pipeline as pipeline  # noqa: F401
from test_operations import operations as operations  # noqa: F401
from test_operations import sync_returns
from test_printing import printing as printing  # noqa: F401
from test_readiness import ready_pipeline as ready_pipeline  # noqa: F401
from test_sticker_archive import archive as archive  # noqa: F401
from test_sticker_archive import saved_mark

SCREENSHOTS = Path("/tmp/pack-v2-theme-review")
PHOTO = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 400">
<rect width="300" height="400" fill="white"/>
<path d="M54 115l76 8-10 150-85-12z" fill="#d3d3d3" stroke="black" stroke-width="4"/>
<path d="M172 116l76-5 14 151-85 13z" fill="#b4b4b4" stroke="black" stroke-width="4"/>
<path d="M49 143l77 8m-84 78 78 9m55-95 75-5m-71 99 79-8" fill="none" stroke="black" stroke-width="4"/>
</svg>"""


@pytest.fixture
def theme_page(operations, printing, client, owner):
    if not shutil.which("chromium"):
        pytest.skip("System Chromium required")
    sync_returns(operations, owner)
    client.app.state.documents = operations[2][0].documents
    errors = []
    SCREENSHOTS.mkdir(exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1440, "height": 1000}, locale="ru-RU", has_touch=True)
        page.on("pageerror", lambda error: errors.append(str(error)))

        def external(route):
            if route.request.resource_type == "image":
                route.fulfill(content_type="image/svg+xml", body=PHOTO)
            else:
                route.abort()

        def request(route):
            req = route.request
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("https://**", external)
        page.route("http://testserver/**", request)
        yield page
        assert not errors, errors
        browser.close()


def geometry(page):
    return page.evaluate("""() => {
      const visible = e => !!e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
      const controls = [...document.querySelectorAll('.btn:has(.ui-icon),.account-menu>summary')].filter(visible);
      const misaligned = controls.flatMap(button => {
        const icon = button.querySelector('svg'), b = button.getBoundingClientRect(), i = icon.getBoundingClientRect();
        return Math.abs((b.top+b.bottom-i.top-i.bottom)/2) > 1 ? [button.textContent.trim() || button.ariaLabel] : [];
      });
      const misalignedText = controls.flatMap(button => {
        const walker = document.createTreeWalker(button, NodeFilter.SHOW_TEXT), boxes = [];
        while (walker.nextNode()) {
          const node = walker.currentNode;
          if (!node.textContent.trim() || node.parentElement.closest('svg') || !visible(node.parentElement)) continue;
          const range = document.createRange(); range.selectNodeContents(node);
          boxes.push(...[...range.getClientRects()].filter(r => r.width && r.height));
        }
        if (!boxes.length) return [];
        const top = Math.min(...boxes.map(r => r.top)), bottom = Math.max(...boxes.map(r => r.bottom));
        const b = button.getBoundingClientRect();
        return Math.abs((b.top+b.bottom-top-bottom)/2) > 2 ? [button.textContent.trim()] : [];
      });
      const photos = [...document.querySelectorAll('.warehouse-photo,.assembly-photos img,.product-name img')].filter(visible).map(e => {
        const r=e.getBoundingClientRect(); return {ratio:r.width/r.height, fit:getComputedStyle(e).objectFit, tag:e.tagName};
      });
      return {overflow:document.documentElement.scrollWidth>innerWidth, misaligned, misalignedText, photos,
        background:getComputedStyle(document.body).backgroundColor};
    }""")


@pytest.mark.parametrize("width", [1440, 1024, 390])
def test_all_sections_fit_and_icons_stay_centered(theme_page, width):
    page = theme_page
    page.set_viewport_size({"width": width, "height": 1000 if width > 700 else 844})
    routes = [
        ("assembly", "/pack"),
        ("orders", "/orders"),
        ("returns", "/returns?tab=acceptance"),
        ("returns-pickup", "/returns"),
        ("products", "/products"),
        ("reports", "/reports"),
        ("return-acts", "/reports/returns"),
        ("stickers", "/reports/stickers"),
        ("logs", "/logs"),
        ("printing", "/settings?tab=printing"),
        ("return-settings", "/settings?tab=returns"),
        ("accounts", "/settings?tab=accounts"),
        ("staff", "/settings?tab=staff"),
    ]
    for name, route in routes:
        response = page.goto("http://testserver" + route)
        assert response.status == 200, (route, response.status)
        if (
            name in ("assembly", "orders", "returns-pickup", "reports", "stickers")
            and page.locator("table").count()
        ):
            headings = [
                text.strip()
                for text in page.locator("table").first.locator("thead th").all_text_contents()
                if text.strip()
            ]
            assert headings[0].startswith("Номер отправления"), (route, headings)
            assert headings[1] == "Фото / Товары", (route, headings)
            assert headings[2].startswith("Кабинет /"), (route, headings)
            assert headings[3] == "Статус площадки", (route, headings)
        if name == "printing":
            expect(
                page.locator("[data-printer-rows] > tr").get_by_label("Принтер", exact=True)
            ).to_have_count(7)
        result = geometry(page)
        assert result["background"] == "rgb(248, 249, 250)"
        assert not result["overflow"], (route, width)
        assert not result["misaligned"], (route, result["misaligned"])
        assert not result["misalignedText"], (route, result["misalignedText"])
        for photo in result["photos"]:
            assert photo["ratio"] == pytest.approx(3 / 4, abs=0.002), (route, photo)
            if photo["tag"] == "IMG":
                assert photo["fit"] == "contain"
        page.screenshot(path=str(SCREENSHOTS / f"{name}-{width}.png"), full_page=True)
    page.goto("http://testserver/pack")
    if width < 700:
        page.locator(".reports-menu>summary").scroll_into_view_if_needed()
        page.locator(".reports-menu>summary").tap()
    else:
        page.locator(".reports-menu>summary").hover()
    expect(page.locator(".reports-menu .menu-list")).to_be_visible()
    page.locator(".reports-menu .menu-list a").filter(has_text="Стикеры").click()
    expect(page).to_have_url("http://testserver/reports/stickers")


@pytest.mark.parametrize("width", [1440, 390])
def test_assembly_and_marking_dialogs_keep_portrait_photos_and_aligned_actions(
    theme_page, ready_pipeline, owner, db, width
):
    page = theme_page
    view = saved_mark(ready_pipeline, owner, db)
    page.set_viewport_size({"width": width, "height": 1000 if width > 700 else 844})
    page.goto("http://testserver/pack")
    expect(page.locator("[data-assembly-modal]")).to_be_visible()
    expect(page.locator("[data-assembly-message]")).not_to_have_class("notice error")
    images = page.locator("[data-assembly-items] .product-name img")
    assert images.count() > 0
    for photo in geometry(page)["photos"]:
        assert photo["ratio"] == pytest.approx(3 / 4, abs=0.002)
    assert not geometry(page)["misaligned"]
    assert not geometry(page)["misalignedText"]
    page.screenshot(path=str(SCREENSHOTS / f"assembly-modal-{width}.png"), full_page=True)
    page.get_by_role("button", name="Отменить сборку", exact=True).click()
    expect(page.locator("[data-assembly-modal]")).to_be_hidden()
    assert ready_pipeline[0].session(owner, UUID(view["id"]))["status"] == "cancelled"
    page.goto("http://testserver/reports/stickers")
    page.locator("[data-sticker-marking]").first.click()
    expect(page.locator("[data-marking-dialog]")).to_be_visible()
    assert not geometry(page)["overflow"]
    assert not geometry(page)["misaligned"]
    assert not geometry(page)["misalignedText"]
    page.screenshot(path=str(SCREENSHOTS / f"marking-modal-{width}.png"), full_page=True)
