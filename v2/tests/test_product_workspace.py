"""Catalogue tabs share grouped products, counters and explicit platform scope."""

from uuid import UUID, uuid4

from conftest import login
from playwright.sync_api import expect
from pydantic import SecretStr
from test_assembly import MUFT
from test_catalog import execute
from test_catalog import setup_catalog as setup_catalog  # noqa: F401
from test_warehouse import link_entry
from test_warehouse import warehouse as warehouse  # noqa: F401
from test_warehouse_browser import browser_page as browser_page  # noqa: F401

from pack_v2.modules.catalog.models import Offer, OfferCode, Product


def test_grouped_counts_and_link_tabs_partition_all_pages(warehouse, setup_catalog, owner, db):
    catalog, connections, _, _ = setup_catalog
    second = connections.create(owner, "Второй", "987", SecretStr("test-other-key"))
    execute(catalog, owner, second, db)
    cards = warehouse.find_offers(owner, MUFT)["items"]
    warehouse.link(owner, uuid4(), entries=[link_entry(c) for c in cards], main_offer_id=UUID(cards[0]["id"]))
    with db.transaction() as tx:
        tx.add_all(Product(name=f"Локальный товар {n}", article=f"LOCAL-{n}") for n in range(32))
    totals = warehouse.totals(owner)
    all_rows = warehouse.listing(owner)
    linked = warehouse.listing(owner, link_state="linked")
    unlinked = warehouse.listing(owner, link_state="unlinked")
    assert len(all_rows["items"]) == 30 < all_rows["total"] == totals["all"]
    assert linked["total"] == 1
    scoped = warehouse.listing(owner, account_ids=(UUID(cards[0]["account_id"]),), link_state="linked")
    assert scoped["total"] == 1 and len(scoped["items"][0]["cards"]) == 2
    assert unlinked["total"] == totals["unlinked"] == totals["all"] - 1
    seen = []
    for page in range(1, unlinked["pages"] + 1):
        seen.extend(warehouse.listing(owner, link_state="unlinked", page=page)["items"])
    assert len(seen) == unlinked["total"]
    assert all(len(row["cards"]) <= 1 for row in seen)
    assert linked["items"][0]["id"] not in {row["id"] for row in seen}


def test_platform_scope_cannot_fall_back_to_unfiltered_catalog(warehouse, setup_catalog, owner, db, client):
    catalog, connections, ozon, _ = setup_catalog
    client.app.state.catalog, client.app.state.connections = catalog, connections
    login(client)
    missing = client.get("/products?market=yandex")
    assert missing.status_code == 200 and 'data-empty-scope="true"' in missing.text
    assert "data-product-row" not in missing.text
    yandex = connections.create(owner, "Маркет", "123", SecretStr("test-yandex-key"), marketplace="yandex")
    with db.transaction() as tx:
        offer = Offer(
            account_id=yandex, name="Товар Яндекса", article="YM-ONLY", marking_declared=True, archived=False
        )
        tx.add(offer)
        tx.flush()
        tx.add(OfferCode(offer_id=offer.id, value="YM-ONLY-BARCODE", kind="barcode", origin="marketplace"))
    response = client.get("/products?market=yandex")
    assert response.status_code == 200
    assert response.text.count("data-product-row") == 1
    assert "YM-ONLY-BARCODE" in response.text and "Честный знак" in response.text
    assert f'data-cab="{yandex}"' in response.text
    crossed = client.get(f"/products?market=yandex&cab={ozon}")
    assert crossed.status_code == 200 and 'data-empty-scope="true"' in crossed.text
    assert "data-product-row" not in crossed.text


def test_archive_and_legacy_match_routes_remain_available(warehouse, setup_catalog, owner, db, client):
    catalog, connections, _, _ = setup_catalog
    client.app.state.catalog, client.app.state.connections = catalog, connections
    with db.transaction() as tx:
        tx.add(Product(name="Архивная карточка", archived=True))
    login(client)
    response = client.get("/products?tab=archive")
    assert response.status_code == 200 and "Архивная карточка" in response.text
    assert "data-product-row" in response.text
    for view in ("new", "linked", "skipped"):
        assert client.get(f"/products?tab=match&view={view}").status_code == 200


def test_product_layout_codes_follow_article_and_filters_wait_for_find(browser_page):
    page = browser_page
    page.goto("http://testserver/products")
    assert page.locator(".products-table thead th").all_text_contents() == [
        "Товар",
        "Карточки площадок",
        "Тип товара",
        "",
    ]
    assert page.locator(".products-tabs .tab").count() == 5
    row = page.locator("[data-product-row]").filter(has_text="Тестовые муфты")
    expect(row).to_be_visible()
    title = row.locator(".warehouse-name").bounding_box()
    article = row.locator(".products-article").bounding_box()
    codes = row.locator(".products-codes").bounding_box()
    assert title["y"] + title["height"] <= article["y"]
    assert article["y"] + article["height"] <= codes["y"]
    expect(row.locator(".products-codes")).to_contain_text(MUFT)
    old_url = page.url
    page.locator("select[name=market]").select_option("ozon")
    assert page.url == old_url
    page.get_by_role("button", name="Найти", exact=True).click()
    assert "market=ozon" in page.url
    page.get_by_role("navigation", name="Разделы каталога").get_by_role(
        "link", name="Без сопоставления"
    ).click()
    expect(page.locator("[data-catalog-link]")).to_be_visible()
    page.goto("http://testserver/products")
    page.screenshot(path="/tmp/pack-v2-products-desktop.png", full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.screenshot(path="/tmp/pack-v2-products-mobile.png", full_page=True)


def test_catalog_refresh_uses_platform_scope(browser_page, setup_catalog, owner):
    _, connections, ozon, _ = setup_catalog
    connections.create(owner, "Маркет", "123", SecretStr("test-yandex-key"), marketplace="yandex")
    page = browser_page
    page.goto("http://testserver/products?market=ozon")
    sent = []

    def refresh(route):
        sent.append(route.request.post_data_json["account_id"])
        route.fulfill(json={"run_ids": [], "errors": []})

    page.route("**/api/v2/catalog/sync", refresh)
    page.get_by_role("button", name="Обновить каталог", exact=True).click()
    expect(page.locator("[data-catalog-message]")).to_contain_text("поставлено в очередь")
    assert sent == [str(ozon)]


def test_native_refresh_form_keeps_the_platform_scope(warehouse, setup_catalog, owner, client, monkeypatch):
    catalog, connections, ozon, _ = setup_catalog
    client.app.state.catalog, client.app.state.connections = catalog, connections
    yandex = connections.create(owner, "Маркет", "123", SecretStr("test-yandex-key"), marketplace="yandex")
    login(client)
    csrf = client.get("/api/v2/me").json()["csrf"]
    sent = []

    def refresh(actor, account_id=None):
        sent.append(account_id)
        return [uuid4()]

    monkeypatch.setattr(catalog, "request_sync", refresh)
    response = client.post("/products/sync", data={"csrf": csrf, "market": "yandex"})
    assert response.status_code == 303 and sent == [yandex]
    assert "market=yandex" in response.headers["location"]
    sent.clear()
    response = client.post("/products/sync", data={"csrf": csrf, "market": "yandex", "cab": str(ozon)})
    assert response.status_code == 400 and sent == []
