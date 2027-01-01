"""Real-page geometry checks for the approved monochrome theme and portrait photos."""

import shutil
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlparse
from uuid import UUID

import pytest
from conftest import PASSWORD, capture_browser_print, login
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


@pytest.fixture
def filter_page(theme_page, client):
    """A local HTTP bridge exercises native POST redirects, which page.route bypasses."""

    class Handler(BaseHTTPRequestHandler):
        def handle_request(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            response = client.request(self.command, self.path, headers=dict(self.headers), content=body)
            self.send_response(response.status_code)
            for name, value in response.headers.items():
                if name.lower() not in {"content-length", "transfer-encoding", "content-encoding"}:
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(response.content)))
            self.end_headers()
            self.wfile.write(response.content)

        do_GET = do_POST = handle_request

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    while server.server_port == 50002:  # Reserved Cloud service port.
        server.server_close()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield theme_page, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_all_lists_apply_selected_filters_without_find(filter_page):
    page, origin = filter_page
    cases = [
        ("/orders", "account_id", None),
        ("/products", "market", "ozon"),
        ("/returns", "q", "Возврат"),
        ("/reports/shipped", "account_id", None),
        ("/reports/returns", "account_id", None),
        ("/reports/stickers", "account_id", None),
        ("/logs", "account_id", None),
        ("/reports/legacy", "category", "events"),
    ]
    for path, name, value in cases:
        assert page.goto(origin + path).status == 200
        form = page.locator("form[data-auto-filters]")
        expect(form).to_have_count(1)
        field = form.locator(f"[name={name}]")
        if name == "q":
            day = form.locator("[name=day]").input_value()
        elif value is None:
            value = field.locator("option").nth(1).get_attribute("value")
        # Wait for the new document, including the redirect after a sticker search.
        with (
            page.expect_event("load"),
            page.expect_response(
                lambda response, path=path: (
                    response.request.is_navigation_request()
                    and response.request.method == "GET"
                    and urlparse(response.url).path == path
                )
            ),
        ):
            if name == "q":
                field.fill(value)
            else:
                field.select_option(value)
        expect(field).to_have_value(value)
        if name == "q":
            assert parse_qs(urlparse(page.url).query)["day"] == [day]
        if path != "/reports/stickers":
            assert parse_qs(urlparse(page.url).query)[name] == [value]


def test_text_search_debounces_restores_caret_and_resets_page(filter_page):
    page, origin = filter_page
    page.goto(origin + "/logs?page=3")
    requests = []
    page.on("request", lambda request: requests.append(request) if request.is_navigation_request() else None)
    search = page.locator("[data-auto-filters] input[name=q]")
    search.fill("A")
    search.fill("AB")
    search.fill("ABC")
    page.wait_for_url("**/logs?**q=ABC")
    expect(search).to_be_focused()
    assert search.evaluate("e => e.selectionStart") == 3
    assert len(requests) == 1
    assert "page" not in parse_qs(urlparse(page.url).query)
    search.fill("ABC")
    page.wait_for_timeout(650)
    assert len(requests) == 1
    search.fill("Запрос с Enter")
    search.press("Enter")
    expect(search).to_have_value("Запрос с Enter")
    page.wait_for_url("**/logs?**q=*")
    expect(page.locator("[data-auto-filters]")).not_to_have_attribute("aria-busy", "true")
    page.wait_for_timeout(650)
    assert len(requests) == 2


def test_composing_text_waits_until_input_is_complete(filter_page):
    page, origin = filter_page
    page.goto(origin + "/products")
    search = page.locator("[data-auto-filters] input[name=q]")
    search.focus()
    search.evaluate(
        "e => {e.dispatchEvent(new CompositionEvent('compositionstart', {bubbles:true})); e.value='Тов'; e.dispatchEvent(new InputEvent('input',{bubbles:true,isComposing:true}));}"
    )
    page.wait_for_timeout(650)
    assert page.url == origin + "/products"
    search.evaluate(
        "e => {e.value='Товар'; e.dispatchEvent(new CompositionEvent('compositionend', {bubbles:true}));}"
    )
    page.wait_for_url("**/products?**q=*")
    expect(search).to_have_value("Товар")
    expect(search).to_be_focused()


def test_sticker_auto_search_uses_post_and_keeps_code_out_of_url(filter_page):
    page, origin = filter_page
    page.goto(origin + "/reports/stickers")
    requests = []
    page.on("request", lambda request: requests.append(request) if request.is_navigation_request() else None)
    code = "0104660291070982215LYt2UggT*5gI91EE92JGnr14nXYedcp3o7pJlmZxCT/MhARgMYHaJFcnPwr6M="
    search = page.locator("[data-auto-filters] input[name=q]")
    search.fill(code)
    page.wait_for_url("**/reports/stickers?search=*")
    expect(search).to_have_value(code)
    expect(search).to_be_focused()
    assert code not in page.url and "04660291070982" not in page.url
    assert [request.method for request in requests] == ["POST", "GET"]
    assert "csrf=" in requests[0].post_data
    since, until = page.get_by_label("Дата с", exact=True), page.get_by_label("Дата по", exact=True)
    until.fill("2026-12-08")
    expect(until).to_have_value("2026-12-08")
    page.wait_for_timeout(250)
    before = len(requests)
    since.fill("2026-12-09")
    expect(until).to_have_js_property(
        "validationMessage", "Дата окончания периода не может быть раньше даты начала."
    )
    page.wait_for_timeout(650)
    assert len(requests) == before
    until.fill("2026-12-10")
    expect(until).to_have_value("2026-12-10")
    page.wait_for_timeout(250)
    assert len(requests) == before + 2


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
        ("replenishment", "/replenishment"),
        ("supplier-settings", "/replenishment?tab=settings"),
        ("supplier-match", "/replenishment?tab=match"),
        ("reports", "/reports/shipped"),
        ("economics", "/reports/economics"),
        ("return-acts", "/reports/returns"),
        ("stickers", "/reports/stickers"),
        ("logs", "/logs"),
        ("printing", "/settings?tab=printing"),
        ("return-settings", "/settings?tab=returns"),
        ("accounts", "/settings?tab=accounts"),
        ("staff", "/settings?tab=staff"),
        ("updates", "/settings?tab=updates"),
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
            ).to_have_count(8)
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
    for label, route in (
        ("Акты возвратов", "/reports/returns"),
        ("Отгруженные товары", "/reports/shipped"),
        ("Пополнение запасов", "/replenishment"),
        ("Стикеры", "/reports/stickers"),
    ):
        summary = page.locator(".reports-menu>summary")
        if width <= 700:
            toggle = page.get_by_role("button", name="Меню", exact=True)
            expect(toggle).to_have_attribute("aria-expanded", "false")
            toggle.tap()
            summary.tap()
            if label == "Акты возвратов":
                page.screenshot(path=str(SCREENSHOTS / "menu-mobile.png"))
        else:
            summary.hover()
        menu = page.locator(".reports-menu .menu-list")
        expect(menu).to_be_visible()
        expect(menu.get_by_role("link", name="Отчёты", exact=True)).to_have_count(0)
        menu.get_by_role("link", name=label, exact=True).click()
        expect(page).to_have_url("http://testserver" + route)
        expect(menu.locator(f'a[href="{route}"]')).to_have_attribute("aria-current", "page")
        if label != "Стикеры":
            expect(page.get_by_role("heading", name=label, exact=True)).to_be_visible()
            if route != "/replenishment":
                expect(page.locator("main .tabs")).to_have_count(0)


def test_mobile_menu_keeps_staff_access_and_supports_touch_and_keyboard(filter_page, client, identity, owner):
    page, origin = filter_page
    identity.create_user(owner, "mobile-packer", PASSWORD, "packer", frozenset({"returns"}))
    client.cookies.clear()
    login(client, "mobile-packer")
    page.set_viewport_size({"width": 320, "height": 480})
    page.goto(origin + "/returns")

    toggle = page.get_by_role("button", name="Меню", exact=True)
    navigation = page.get_by_role("navigation", name="Основные разделы")
    expect(navigation).to_be_hidden()
    toggle.tap()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    expect(navigation.get_by_role("link")).to_have_count(1)
    returns = navigation.get_by_role("link", name="Возвраты")
    expect(returns).to_have_attribute("aria-current", "page")
    expect(returns.locator(".nav-count")).to_have_text("0")

    account = page.locator(".account-menu > summary")
    account.tap()
    settings = page.get_by_role("link", name="Настройки")
    expect(settings).to_have_attribute("href", "/settings/printing")
    expect(page.get_by_role("button", name="Выйти")).to_be_visible()
    account.press("Escape")
    expect(settings).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    account.press("Escape")
    expect(toggle).to_be_focused()
    expect(navigation).to_be_hidden()

    toggle.tap()
    page.touchscreen.tap(2, 270)
    expect(navigation).to_be_hidden()
    page.set_viewport_size({"width": 1024, "height": 768})
    expect(toggle).to_be_hidden()
    expect(returns).to_be_visible()


@pytest.mark.parametrize("width", [1440, 390])
def test_assembly_and_marking_dialogs_keep_portrait_photos_and_aligned_actions(
    theme_page, ready_pipeline, owner, db, width
):
    page = theme_page
    capture_browser_print(page)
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


def test_supplier_preview_mapping(theme_page):
    page = theme_page
    page.goto("http://testserver/replenishment?tab=settings")
    page.locator("input[name=file]").set_input_files(
        dict(name="test.csv", mimeType="text/csv", buffer="sku;qty\n001;В наличии".encode())
    )
    page.get_by_role("button", name="Предпросмотр полей").click()
    row = page.locator(".supply-preview tbody tr").nth(1)
    expect(row).to_be_visible()
    for width in (1440, 860, 390):
        page.set_viewport_size({"width": width, "height": 900})
        form = page.locator("form:has(.supply-grid)")
        left = form.locator("h2").first.bounding_box()["x"]
        assert left - form.bounding_box()["x"] >= 16
        for grid in form.locator(".supply-grid").all():
            controls = grid.locator("input,select").all()
            assert controls[0].bounding_box()["x"] == left
            assert len({c.bounding_box()["height"] for c in controls}) == 1
            assert len({c.bounding_box()["y"] for c in controls}) == (
                2 if width == 1440 else 3 if width == 860 else 6
            )
        assert not geometry(page)["overflow"]
    expect(row).to_contain_text("B · 2")
    expect(row).to_contain_text("В наличии")
    page.locator("input[name=stock]").fill("2")
    expect(row).to_contain_text("Остаток")
    page.locator("input[name=header]").fill("0")
    expect(row).not_to_be_visible()


def test_replenishment_warehouse_popover(theme_page, db):
    from uuid import uuid4

    from pack_v2.modules.catalog.models import CommerceItem, Product, StockNorm, Supplier, SupplierLine

    pid, sid = uuid4(), uuid4()
    with db.transaction() as tx:
        tx.add(Product(id=pid, name="Sample", article="SKU-001"))
        tx.add(StockNorm(target=pid, quantity=4))
        tx.add(Supplier(id=sid, title="Поставщик", config={}, revision=uuid4()))
        tx.flush()
        tx.add(
            CommerceItem(
                external_id="sample", product_id=pid, payload={"balances": {"Реутов": "0", "Москва": "0"}}
            )
        )
        tx.add(
            SupplierLine(
                supplier=sid,
                key="1",
                target=pid,
                manual=False,
                data={"article": "SKU-001", "stock": "В наличии", "price": "77 900,00 RUB", "cost": "55000₽"},
            )
        )
    page = theme_page
    page.goto("http://testserver/replenishment?q=SKU-001")
    table = page.locator(".supply .panel > .table-scroll > table")
    assert table.evaluate("""table => {
        const panel = table.parentElement.parentElement;
        const box = panel.getBoundingClientRect();
        return [table.tHead, table.tBodies[0].rows[0]].every(row => {
            const rect = row.getBoundingClientRect();
            return Math.abs(rect.left - box.left - panel.clientLeft) < 1 &&
                   Math.abs(rect.width - panel.clientWidth) < 1;
        }) && Math.abs(table.getBoundingClientRect().top - box.top - panel.clientTop) < 1;
    }""")
    page.evaluate("""Object.defineProperty(navigator, 'clipboard', {
        value: {writeText: async value => {window.copied = value}}
    })""")
    expect(table.locator(".supply-copy")).to_have_count(2)
    for label, value in [("Копировать название товара", "Sample"), ("Копировать мой артикул", "SKU-001")]:
        copy = table.get_by_role("button", name=label)
        copy.click(timeout=5000)
        expect(copy.locator("use")).to_have_attribute("href", "#ui-check")
        assert page.evaluate("window.copied") == value
    stock = page.locator(".supply-balances")
    button = stock.locator("button")
    expect(button).to_have_text("Мой: 0 шт.")
    badge = stock.locator(".need-badge")
    expect(badge).to_have_text("Можно заказать: 4 шт.")
    assert badge.bounding_box()["x"] > button.bounding_box()["x"]
    assert abs(badge.bounding_box()["y"] - button.bounding_box()["y"]) < 5
    expect(table.locator(".zero-stock")).to_have_count(0)
    expect(table.locator("th")).to_have_count(3)
    expect(table.locator("tbody td")).to_have_count(3)
    expect(table.locator(".supply-price strong")).to_have_text("Цена: 77900₽")
    expect(table.locator(".supply-price .muted")).to_have_text("Себестоимость: 55000₽")
    expect(stock.locator(".supplier-stock.muted")).to_have_text("Поставщик: В наличии")
    button.hover()
    tip = stock.locator(".balance-detail")
    expect(tip).to_be_visible()
    expect(tip).to_contain_text("Реутов")
    expect(tip).to_contain_text("Москва")
    table.locator(".supplier-stock").hover()
    expect(tip).not_to_be_visible()

    expect(page.locator("select[name=stock], input[name=qty]")).to_have_count(0)
    expect(page.get_by_role("button", name="Остаток")).to_be_visible()
    page.get_by_role("button", name="Цена", exact=True).click(timeout=5000)
    menu = page.locator("#sort-price")
    expect(menu).to_be_visible()
    menu.get_by_text("По убыванию").click(timeout=5000)
    page.wait_for_url("**/*direction=desc*", timeout=5000)
    expect(page.locator("th[aria-sort=descending] button")).to_have_text("Цена")
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator("th[aria-sort=descending] button").click(timeout=5000)
    expect(menu).to_be_in_viewport(ratio=1)
    page.keyboard.press("Escape")
    expect(menu).not_to_be_visible()
    expect(page.locator("input[name=q]")).to_have_value("SKU-001")
    chips = page.locator(".supply-chips")
    expect(chips.locator("a")).to_have_count(3)
    chips.get_by_text("Цена · По убыванию").click(timeout=5000)
    expect(page.locator("th[aria-sort=ascending] button")).to_have_text("Товар")
    chips.get_by_text("Сбросить фильтры").click(timeout=5000)
    expect(chips).to_have_count(0)
    expect(page.locator("input[name=q]")).to_have_value("")


def test_manual_supplier_picker(theme_page, db):
    from uuid import uuid4

    from pack_v2.modules.catalog.models import Product, Supplier, SupplierLine

    sid = uuid4()
    with db.transaction() as tx:
        tx.add(Product(name="Мой товар", article="LOCAL-123"))
        tx.add(Supplier(id=sid, title="Vendor", config={}, revision=uuid4()))
        tx.flush()
        tx.add(
            SupplierLine(
                supplier=sid,
                key="x",
                target=None,
                manual=False,
                data={"article": "External", "barcode": "", "stock": "В наличии"},
            )
        )
    page = theme_page
    page.goto("http://testserver/replenishment?tab=match")
    page.get_by_role("button", name="Выбрать вручную").click()
    dialog = page.locator("[data-supplier-picker]")
    with page.expect_response(
        lambda response: (
            urlparse(response.url).path == "/api/v2/catalog/warehouse"
            and parse_qs(urlparse(response.url).query).get("q") == ["LOCAL-123"]
        )
    ) as result:
        dialog.locator("input").fill("LOCAL-123")
    assert result.value.ok
    expect(dialog.locator("[role=status]")).to_contain_text("Найдено", timeout=15000)
    dialog.get_by_role("button", name="Мой товар · LOCAL-123").click()
    expect(page.locator("select[name=target] option:checked")).to_have_text("Мой товар · LOCAL-123")
    page.get_by_role("button", name="Сопоставить", exact=True).click()
    expect(page.locator("[data-find-product]")).to_have_count(0)
    page.goto("http://testserver/replenishment")
    expect(page.locator(".supply tbody")).to_contain_text("External")


def test_list_pager(theme_page, db, client):
    from pack_v2.modules.catalog.models import Product

    with db.transaction() as tx:
        tx.add_all([Product(name=f"PagerItem {i}") for i in range(108)])
    page = theme_page
    page.context.add_cookies(
        [{"name": k, "value": v, "url": "http://testserver/"} for k, v in client.cookies.items()]
    )
    page.goto("http://testserver/products?q=PagerItem")
    rows = page.locator("[data-product-select]")
    expect(rows).to_have_count(20)
    page.locator("[data-page-size]").select_option("10")
    expect(rows).to_have_count(10)
    page.get_by_role("link", name="Страница 3", exact=True).click(timeout=5000)
    expect(page.locator(".list-pager [aria-current]")).to_have_text("3")
    assert "q=PagerItem" in page.url


def test_replenishment_badges_align(theme_page, db, client):
    from uuid import uuid4

    from pack_v2.modules.catalog.models import CommerceItem, Product, StockNorm, Supplier, SupplierLine

    sid = uuid4()
    with db.transaction() as tx:
        tx.add(Supplier(id=sid, title="Test", config={}, revision=uuid4()))
        for qty in (7, 120):
            pid = uuid4()
            tx.add(Product(id=pid, name=f"Sample {qty}"))
            tx.flush()
            tx.add(StockNorm(target=pid, quantity=10))
            tx.add(CommerceItem(external_id=str(pid), product_id=pid, payload={"balances": {"A": str(qty)}}))
            tx.add(SupplierLine(supplier=sid, key=str(qty), target=pid, manual=False, data={"stock": "5"}))
    page = theme_page
    page.goto("http://testserver/replenishment")
    badges = page.locator(".need-badge")
    expect(badges).to_have_count(2)
    expect(page.locator(".need-badge.is-short")).to_have_text("Можно заказать: 3 шт.")
    expect(page.locator(".need-badge.is-enough")).to_have_text("Достаточно")
    for width in (1440, 1024, 390):
        page.set_viewport_size({"width": width, "height": 900})
        boxes = [badge.bounding_box() for badge in badges.all()]
        assert abs(boxes[0]["x"] - boxes[1]["x"]) < 1
        for box, button in zip(boxes, page.locator(".own-stock button").all(), strict=True):
            rect = button.bounding_box()
            assert rect["x"] + rect["width"] < box["x"]
            assert abs(box["y"] + box["height"] / 2 - rect["y"] - rect["height"] / 2) < 1

    # Playwright only intercepts the first request in an HTTP redirect chain.
    def archive_request(route):
        req = route.request
        response = client.post(req.url, headers=req.headers, content=req.post_data_buffer)
        assert response.status_code == 303
        destination = client.get(response.headers["location"])
        route.fulfill(status=destination.status_code, content_type="text/html", body=destination.content)

    page.route("http://testserver/replenishment/archive**", archive_request)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.locator("[data-supply-item]").first.check(timeout=5000)
    expect(page.locator("#supply-bulk button")).to_be_enabled()
    page.locator("[data-supply-all]").check(timeout=5000)
    expect(page.locator("[data-supply-item]:checked")).to_have_count(2)
    page.get_by_role("button", name="В архив", exact=True).click(timeout=5000)
    expect(badges).to_have_count(0)
    with db.transaction() as tx:
        assert not tx.get(Product, pid).archived
    page.goto("http://testserver/replenishment?tab=archive")
    expect(badges).to_have_count(2)
    page.locator("[data-supply-item]").first.check(timeout=5000)
    page.get_by_role("button", name="Вернуть из архива").click(timeout=5000)
    expect(badges).to_have_count(1)
    page.goto("http://testserver/replenishment")
    expect(badges).to_have_count(1)


def test_replenishment_groups(theme_page, db):
    from uuid import uuid4

    from pack_v2.modules.catalog.commerce import import_xml
    from pack_v2.modules.catalog.models import CommerceSettings, Product, Supplier, SupplierLine

    sid = uuid4()
    with db.transaction() as tx:
        cfg = {}
        import_xml(
            tx,
            """<КоммерческаяИнформация xmlns="urn:1C">
        <Классификатор><Группы><Группа><Ид>root</Ид><Наименование>Коляски</Наименование>
        <Группы><Группа><Ид>child</Ид><Наименование>Прогулочные</Наименование></Группа></Группы>
        </Группа></Группы></Классификатор>
        <Каталог><Товары>
        <Товар><Ид>one</Ид><Наименование>Model One</Наименование><Группы><Ид>child</Ид></Группы></Товар>
        <Товар><Ид>two</Ид><Наименование>Model Two</Наименование><Группы><Ид>root</Ид></Группы></Товар>
        <Товар><Ид>three</Ид><Наименование>Model Three</Наименование>
        <Группы><Группа><Ид>c01e8e3e-d1ae-11eb-80a1-94085327b448</Ид>
        <Наименование>Anex</Наименование></Группа></Группы></Товар>
        </Товары></Каталог></КоммерческаяИнформация>""".encode(),
            cfg,
        )
        import_xml(
            tx,
            """<КоммерческаяИнформация><ПакетПредложений><Предложения>
        <Предложение><Ид>one</Ид><Количество>5</Количество></Предложение>
        </Предложения></ПакетПредложений></КоммерческаяИнформация>""".encode(),
            cfg,
        )
        tx.add(CommerceSettings(id=1, config=cfg))
        tx.add(Supplier(id=sid, title="Samples", config={}, revision=uuid4()))
        tx.flush()
        from sqlalchemy import select

        for product in tx.scalars(select(Product).where(Product.name.like("Model %"))):
            tx.add(SupplierLine(supplier=sid, target=product.id, key=product.name, manual=False, data={}))
    page = theme_page
    page.goto(f"http://testserver/replenishment?sid={sid}")
    rows = page.locator(".supply-list tbody tr")
    group = page.locator("select[name=group]")
    expect(rows).to_have_count(3)
    expect(group.locator("option")).to_have_text(["Все группы", "Anex", "Коляски", "Коляски / Прогулочные"])
    group.select_option(label="Anex")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("Model Three")
    group.select_option("root")
    expect(rows).to_have_count(2)
    group.select_option("child")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("Model One")
    page.locator(".supply-chips").get_by_text("Коляски / Прогулочные").click(timeout=5000)
    expect(rows).to_have_count(3)
    expect(page.locator("select[name=sid]")).to_have_value(str(sid))


def test_showcase_cart(theme_page, client, db):
    from test_showcases import setup_store

    p = theme_page
    setup_store(client, db)
    p.set_default_timeout(4500)
    p.goto("http://testserver/replenishment?tab=showcases")
    p.fill("#showcase-settings [name=title]", "Brand")
    p.fill("#showcase-settings [name=pin]", "0123")
    p.locator("#showcase-settings button.primary").click()
    p.wait_for_url("**/replenishment?tab=showcases&edit=*")
    p.goto(p.url)
    link = p.locator("#store-link").get_attribute("href")
    p.goto("http://testserver" + link)
    row = p.locator("tr").filter(has_text="Cloud T")
    expect(row.locator("input")).to_have_value("0")
    step = row.locator(".step")
    row.locator("input").fill("2")
    expect(step).to_have_css("background-color", "rgb(0, 0, 0)")
    row.locator("input").fill("0")
    expect(step).not_to_have_css("background-color", "rgb(0, 0, 0)")
    row.locator("[data-d='1']").click()
    expect(step).to_have_css("background-color", "rgb(0, 0, 0)")
    expect(step.locator("input")).to_have_css("color", "rgb(255, 255, 255)")
    p.click("#basket")
    expect(step).to_have_css("background-color", "rgb(0, 0, 0)")
    expect(p.locator("h2")).to_contain_text("1")
    assert p.locator("#download").bounding_box()["y"] < p.locator("table").bounding_box()["y"]
    p.fill("#pin", "0123")
    p.click("#unlock button")
    expect(p.locator("table")).to_contain_text("987")
    p.click("[data-d='-1']")
    expect(p.locator("main")).to_contain_text("Корзина пуста")
    p.click("#back")
    for button in p.locator("[data-d='1']").all():
        button.click()
    p.click("#basket")
    expect(p.locator(".cart .step")).to_have_count(2)
    p.get_by_role("button", name="Очистить корзину").click()
    expect(p.locator("main")).to_contain_text("Корзина пуста")
    p.reload()
    expect(p.locator("#count")).to_have_text("0")
    expect(p.locator(".step.selected")).to_have_count(0)


def test_showcase_retry(theme_page, client, db):
    from test_showcases import setup_store

    p = theme_page
    config = setup_store(client, db)
    result = client.post("/replenishment/showcases", data=config)
    token = result.headers["location"].split("edit=")[1]
    client.cookies.clear()
    p.route("**/static-v2/**", lambda route: route.abort())
    p.clock.install()
    pending = []

    def delay(route):
        if route.request.method == "POST" and not pending:
            pending.append(route)
        else:
            route.fallback()

    p.route("**/showcase", delay)
    p.goto("http://testserver/showcase#" + token)
    expect(p.locator("main")).to_contain_text("Загрузка")
    p.clock.fast_forward(31000)
    expect(p.locator("main")).to_contain_text("30 секунд")
    p.get_by_text("Повторить").click()
    expect(p.locator("tbody")).to_contain_text("Cloud T")


def test_replenishment_independent_stocks(theme_page, db):
    from uuid import uuid4

    from pack_v2.modules.catalog.models import CommerceItem, CommerceSettings, Product, StockNorm

    pid = uuid4()
    with db.transaction() as tx:
        tx.add(Product(id=pid, name="Sample", article="SKU"))
        tx.add(StockNorm(target=pid, quantity=5))
        tx.flush()
        for key, title, warehouse, qty in [(1, "ANEX", "Москва", "0"), (2, "Остатки ИП", "Реутов", "3")]:
            tx.add(CommerceSettings(id=key, config={"title": title, "warehouses": {"w": warehouse}}))
            tx.add(
                CommerceItem(
                    source_id=key, external_id="same", product_id=pid, payload={"balances": {"w": qty}}
                )
            )
    page = theme_page
    page.goto("http://testserver/replenishment")
    buttons = page.locator(".own-stock button")
    expect(buttons).to_have_text(["ANEX: 0 шт.", "Остатки ИП: 3 шт."])
    expect(page.locator(".need-badge")).to_have_text("Можно заказать: 2 шт.")
    for i, warehouse in enumerate(["Москва", "Реутов"]):
        button = buttons.nth(i)
        button.hover(timeout=5000)
        tip = page.locator("#" + button.get_attribute("popovertarget"))
        expect(tip).to_be_visible()
        expect(tip).to_contain_text(warehouse)
        expect(tip.locator("div")).to_have_count(2)
    with db.transaction() as tx:
        tx.get(CommerceItem, (2, "same")).payload = {}
    page.reload()
    expect(buttons).to_have_text(["ANEX: 0 шт.", "Остатки ИП: —"])
    expect(buttons.nth(1)).to_be_disabled()


def test_showcase_stock_and_pages(theme_page, client, db):
    from uuid import uuid4

    from pack_v2.modules.catalog.models import CommerceItem, CommerceSettings, Product

    with db.transaction() as tx:
        for key, name, warehouse in [(1, "ANEX", "Москва"), (2, "Остатки ИП", "Реутов")]:
            tx.add(CommerceSettings(id=key, config=dict(title=name, warehouses={"w": warehouse})))
        products = [Product(id=uuid4(), name=f"Sample {i:02}") for i in range(21)]
        tx.add_all(products)
        tx.flush()
        for i, product in enumerate(products):
            for key in (1, 2):
                tx.add(
                    CommerceItem(
                        source_id=key,
                        external_id=str(i),
                        product_id=product.id,
                        payload={} if key == 2 and i == 0 else {"balances": {"w": str(key + 1)}},
                    )
                )
    csrf = client.get("/api/v2/me").json()["csrf"]
    response = client.post("/replenishment/showcases", data=dict(csrf=csrf, title="Shop", pin="1234"))
    token = response.headers["location"].split("edit=")[1]
    p = theme_page
    p.goto("http://testserver/showcase#" + token)
    expect(p.locator("#rows tr")).to_have_count(20)
    first = p.locator("#rows tr").first
    expect(first.locator(".stock-line")).to_have_text(["ANEX: 2 шт.", "Остатки ИП: —"])
    first.locator("button.stock-line").hover()
    expect(p.locator(".stock-detail:popover-open")).to_contain_text("Москва")
    expect(p.locator(".stock-detail:popover-open")).not_to_contain_text("Реутов")
    first.locator("[data-d='1']").click()
    p.fill("#q", "Sample")
    expect(p.locator("#size option")).to_have_text(["10", "20", "50", "100"])
    p.select_option("#size", "10")
    p.locator("#pager button").last.click()
    expect(p.locator("#rows tr")).to_have_count(1)
    expect(p.locator("#q")).to_have_value("Sample")
    p.select_option("#size", "100")
    expect(p.locator("#rows tr")).to_have_count(21)
    expect(first.locator(".step input")).to_have_value("1")


def test_showcase_mobile_filters(theme_page, client, db):
    from test_showcases import setup_store

    p = theme_page
    config = setup_store(client, db)
    result = client.post("/replenishment/showcases", data=config)
    token = result.headers["location"].split("edit=")[1]
    client.cookies.clear()
    p.set_viewport_size({"width": 390, "height": 844})
    p.goto("http://testserver/showcase#" + token)
    expect(p.locator("#q")).to_be_visible()
    expect(p.locator("#rows tr")).to_have_count(2)
    p.click("#openFilters")
    p.click("#supplier")
    p.get_by_role("button", name="Brand", exact=True).click()
    p.click("#panel header button")
    expect(p.locator("#rows tr")).to_have_count(2)
    p.click("#openFilters")
    p.click("#stock")
    p.get_by_role("button", name="В наличии", exact=True).click()
    expect(p.locator("#apply")).to_contain_text("1")
    p.click("#apply")
    expect(p.locator("#rows .supplier")).to_have_text("Brand: —")
    p.click("#openSort")
    p.get_by_role("button", name="Сначала дешевле").click()
    p.click("[data-d='1']")
    expect(p.locator("#cartBar")).to_contain_text("1 500 ₽")
    assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
    p.click("#cartBar")
    expect(p.locator(".cart .step input")).to_have_value("1")
