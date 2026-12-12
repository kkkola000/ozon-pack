import shutil

import pytest
from conftest import login
from playwright.sync_api import expect, sync_playwright
from pydantic import SecretStr
from test_catalog import execute
from test_catalog import setup_catalog as setup_catalog
from test_warehouse import warehouse as warehouse


@pytest.fixture
def browser_page(warehouse, setup_catalog, client):
    catalog, connections, _, _ = setup_catalog
    client.app.state.catalog = catalog
    client.app.state.connections = connections
    login(client)
    errors = []
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1600, "height": 1050})
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("https://**", lambda route: route.abort())

        def route(request):
            r = request.request
            response = client.request(r.method, r.url, headers=r.headers, content=r.post_data_buffer)
            request.fulfill(
                status=response.status_code, headers=dict(response.headers), body=response.content
            )

        page.route("http://testserver/**", route)
        yield page
        assert not errors, errors
        browser.close()


def test_local_card_and_own_code_saved_in_browser(browser_page, warehouse, owner):
    page = browser_page
    page.goto("http://testserver/products/new")
    page.get_by_label("Название в панели", exact=True).fill("Пакет упаковочный ANEX")
    page.get_by_label("Артикул в панели", exact=True).fill("PACK-01")
    page.locator("[data-own-code]").fill("ANEX-PACK-01")
    page.get_by_role("button", name="Добавить", exact=True).click()
    page.get_by_role("button", name="Сохранить", exact=True).click()
    page.wait_for_url("**/products/items/*?saved=1")
    expect(page.get_by_text("Изменения сохранены.", exact=True)).to_be_visible()
    assert warehouse.listing(owner, query="ANEX-PACK-01")["total"] == 1
    page.screenshot(path="/tmp/ozon-pack-v2-a18-product-card.png", full_page=True)
    page.set_viewport_size({"width": 390, "height": 900})
    assert page.locator("body").evaluate("(e)=>e.scrollWidth") <= 390


def test_match_primary_and_grouped_catalog(browser_page, warehouse, setup_catalog, owner, db):
    catalog, connections, _, _ = setup_catalog
    second = connections.create(owner, "ANEX второй", "987", SecretStr("test-other-key"))
    execute(catalog, owner, second, db)
    page = browser_page
    page.goto("http://testserver/products?tab=match")
    expect(page.locator("[data-match-group]")).to_have_count(1)
    page.locator("[data-match-group] input[type=radio]").last.check()
    page.get_by_role("button", name="Подтвердить", exact=True).click()
    expect(page.locator("[data-match-group]")).to_have_count(0)
    page.goto("http://testserver/products")
    expect(page.get_by_text("Сопоставлено карточек: 2", exact=True)).to_be_visible()
    page.screenshot(path="/tmp/ozon-pack-v2-a18-catalog.png", full_page=True)


def test_create_kit_and_manual_insert_using_picker(browser_page, warehouse, owner):
    page = browser_page
    page.goto("http://testserver/products?tab=sets")
    page.get_by_role("button", name="Создать комплект", exact=True).click()
    dialog = page.locator("[data-catalog-picker]")
    expect(dialog).to_be_visible()
    row = dialog.locator(".catalog-picker-row").filter(has_text="Тестовые муфты")
    row.get_by_role("button", name="Выбрать", exact=True).click()
    page.wait_for_url("**/composition?kind=kit")
    expect(page.locator("[name=kind]")).to_have_value("kit")
    page.get_by_role("button", name="+ По штрихкоду", exact=True).click()
    page.get_by_label("Название компонента", exact=True).fill("Подарочная упаковка")
    page.get_by_label("Товарный ШК", exact=True).fill("ANEX-PACK-DEMO")
    page.get_by_role("button", name="Добавить", exact=True).click()
    page.get_by_role("button", name="Сохранить", exact=True).click()
    page.wait_for_url("**/composition")
    expect(page.get_by_text("Подарочная упаковка", exact=True)).to_be_visible()
    assert warehouse.listing(owner, kind="composed")["total"] == 1
    page.screenshot(path="/tmp/ozon-pack-v2-a18-composition.png", full_page=True)


def test_manual_link_picker_saves_explicit_card_selection(browser_page, setup_catalog, owner, db):
    catalog, connections, _, _ = setup_catalog
    second = connections.create(owner, "Другой кабинет", "222", SecretStr("test-key"))
    execute(catalog, owner, second, db)
    page = browser_page
    page.goto("http://testserver/products?tab=match")
    page.get_by_role("button", name="+ Сопоставить вручную", exact=True).click()
    dialog = page.locator("[data-catalog-picker]")
    rows = dialog.locator("[data-picker-results] .catalog-picker-row").filter(has_text="Тестовые муфты")
    expect(rows).to_have_count(2)
    rows.nth(0).get_by_role("button", name="Выбрать", exact=True).click()
    rows.nth(1).get_by_role("button", name="Выбрать", exact=True).click()
    dialog.get_by_role("button", name="Сохранить", exact=True).click()
    page.wait_for_url("**/products/items/*?saved=1")
    expect(page.get_by_text("Карточек площадок: 2", exact=True)).to_be_visible()


def test_lost_save_response_retries_exact_command_without_duplicate(browser_page, warehouse, owner, client):
    page = browser_page
    page.goto("http://testserver/products/new")
    page.get_by_label("Название в панели", exact=True).fill("Повтор без дубля")
    page.locator("[data-own-code]").fill("original-stock-code")
    page.get_by_role("button", name="Добавить", exact=True).click()
    sent = []

    def lose(route):
        sent.append(route.request.post_data_json)
        request = route.request
        response = client.request(
            request.method, request.url, headers=request.headers, content=request.post_data_buffer
        )
        assert response.status_code == 200
        route.abort()

    page.route("http://testserver/api/v2/catalog/items", lose, times=1)
    page.get_by_role("button", name="Сохранить", exact=True).click()
    retry = page.get_by_role("button", name="Повторить прежний запрос", exact=True)
    expect(retry).to_be_visible()
    assert warehouse.listing(owner, query="original-stock-code")["total"] == 1
    # A changed form must not change the operation awaiting acknowledgement.
    page.get_by_label("Название в панели", exact=True).fill("Несохранённое изменение")
    retry.click()
    page.wait_for_url("**/products/items/*")
    assert warehouse.listing(owner, query="original-stock-code")["total"] == 1
    expect(page.get_by_label("Название в панели", exact=True)).to_have_value("Повтор без дубля")
    assert len(sent) == 1
