"""Catalogue tabs share grouped products, counters and explicit platform scope."""

from uuid import UUID, uuid4

from conftest import login
from playwright.sync_api import expect
from pydantic import SecretStr
from test_assembly import MUFT
from test_catalog import execute
from test_catalog import setup_catalog as setup_catalog  # noqa: F401
from test_exact_matching import card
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


def test_product_layout_codes_follow_article_and_filters_apply_automatically(browser_page):
    page = browser_page
    page.goto("http://testserver/products")
    assert page.locator(".products-table thead th").all_text_contents() == [
        "Товар",
        "Карточки площадок",
        "Остаток",
        "Цена",
        "",
    ]
    assert page.locator(".products-tabs .tab").count() == 3
    expect(page.locator('.products-tabs a[href*="tab=match"]')).to_have_text("Сопоставление")
    expect(
        page.locator('.products-tabs a[href*="tab=unlinked"], .products-tabs a[href*="tab=archive"]')
    ).to_have_count(0)
    row = page.locator("[data-product-row]").filter(has_text="Тестовые муфты")
    expect(row).to_be_visible()
    title = row.locator(".warehouse-name").bounding_box()
    article = row.locator(".products-article").bounding_box()
    codes = row.locator(".products-codes").bounding_box()
    assert title["y"] + title["height"] <= article["y"]
    assert article["y"] + article["height"] <= codes["y"]
    expect(row.locator(".products-codes")).to_contain_text(MUFT)
    page.locator("select[name=market]").select_option("ozon")
    page.wait_for_url("**/products?**market=ozon**")
    assert "market=ozon" in page.url
    page.get_by_role("navigation", name="Разделы каталога").get_by_role(
        "link", name="Сопоставление", exact=True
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


def test_select_all_products_opens_an_explicit_matching_draft(browser_page, setup_catalog, owner, db):
    catalog, connections, _, _ = setup_catalog
    second = connections.create(owner, "Второй кабинет", "987", SecretStr("test-other-key"))
    execute(catalog, owner, second, db)
    page = browser_page
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("http://testserver/products?q=PF-M02")
    choices = page.locator("[data-product-select]")
    expect(choices).to_have_count(2)
    master = page.locator("[data-catalog-select-all]")
    action = page.get_by_role("button", name="Сопоставить выбранные", exact=True)
    expect(action).to_be_disabled()
    writes = []
    page.on("request", lambda req: writes.append(req.url) if req.method == "POST" else None)
    master.check()
    expect(page.locator("[data-product-select]:checked")).to_have_count(2)
    expect(page.locator("[data-catalog-selected-count]")).to_have_text("Выбрано: 2")
    choices.first.uncheck()
    expect(master).to_have_js_property("indeterminate", True)
    expect(action).to_be_disabled()
    master.check()
    action.click()
    dialog = page.locator("[data-catalog-picker]")
    expect(dialog).to_be_visible()
    expect(dialog.locator("[data-picker-selected] .catalog-picker-row")).to_have_count(2)
    assert writes == []
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    dialog.get_by_role("button", name="Сохранить", exact=True).click()
    page.wait_for_url("**/products/items/*?saved=1")
    expect(page.get_by_text("Карточек площадок: 2", exact=True)).to_be_visible()
    assert len(writes) == 1


def test_select_all_match_suggestions_confirms_each_group_separately(
    browser_page, setup_catalog, warehouse, owner, db
):
    catalog, connections, first, _ = setup_catalog
    second = connections.create(owner, "Второй кабинет", "987", SecretStr("test-other-key"))
    execute(catalog, owner, second, db)
    with db.transaction() as tx:
        for account in (first, second):
            offer = Offer(account_id=account, name="Другой товар", article="SECOND", archived=False)
            tx.add(offer)
            tx.flush()
            tx.add(OfferCode(offer_id=offer.id, value="SECOND-BARCODE", kind="other", origin="manual"))
    page = browser_page
    page.goto("http://testserver/products?tab=match")
    expect(page.locator("[data-match-group]")).to_have_count(2)
    master = page.locator("[data-catalog-select-all]")
    master.check()
    expect(page.locator("[data-match-select]:checked")).to_have_count(2)
    master.uncheck()
    expect(page.locator("[data-match-select]:checked")).to_have_count(0)
    master.check()
    assert warehouse.listing(owner, link_state="linked")["total"] == 0
    page.on("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="Подтвердить выбранные", exact=True).click()
    expect(page.locator("[data-catalog-message]")).to_contain_text("Подтверждено: 2")
    assert warehouse.listing(owner, link_state="linked")["total"] == 2
    expect(master).to_be_disabled()
    expect(page.locator("[data-match-select]:disabled")).to_have_count(2)
    expect(page.locator("[data-catalog-selected-count]")).to_have_text("Выбрано: 0")


def test_picker_select_all_respects_visible_filter_and_keeps_other_choices(
    browser_page, setup_catalog, owner, db
):
    catalog, connections, first, _ = setup_catalog
    second = connections.create(owner, "Второй кабинет", "987", SecretStr("test-other-key"))
    execute(catalog, owner, second, db)
    page = browser_page
    page.goto("http://testserver/products?tab=match")
    page.locator("[data-catalog-link]").click()
    dialog = page.locator("[data-catalog-picker]")
    dialog.get_by_label("Поиск в каталоге").fill("PF-M02")
    expect(dialog.locator("[data-picker-results] .catalog-picker-row")).to_have_count(2)
    master = dialog.locator("[data-picker-select-all]")
    master.check()
    expect(dialog.locator("[data-picker-selected] .catalog-picker-row")).to_have_count(2)
    dialog.locator("[data-picker-selected] .catalog-picker-row").first.get_by_role(
        "button", name="Убрать"
    ).click()
    expect(master).to_have_js_property("indeterminate", True)
    master.check()
    expect(dialog.locator("[data-picker-selected] .catalog-picker-row")).to_have_count(2)
    dialog.get_by_label("Кабинет карточки").select_option(str(first))
    expect(dialog.locator("[data-picker-results] .catalog-picker-row")).to_have_count(1)
    master.uncheck()
    expect(dialog.locator("[data-picker-selected] .catalog-picker-row")).to_have_count(1)
    expect(dialog.locator("[data-picker-selected-count]")).to_have_text("Выбрано: 1")
    dialog.get_by_role("button", name="Отмена", exact=True).click()
    expect(dialog).to_be_hidden()
    page.locator("[data-catalog-link]").click()
    expect(dialog.locator("[data-picker-selected] .catalog-picker-row")).to_have_count(0)


def test_exact_suggestions_show_only_matching_cards_and_keep_primary_choices_independent(
    browser_page, setup_catalog, warehouse, owner, db
):
    _, connections, first, _ = setup_catalog
    second = connections.create(owner, "Второй", "701", SecretStr("test-key"))
    third = connections.create(owner, "Третий", "702", SecretStr("test-key"))
    with db.transaction() as tx:
        card(tx, first, "STRICT", ["one"])
        card(tx, second, "BRIDGE", ["one", "two"])
        card(tx, third, "STRICT", ["two"])
        card(tx, first, "STRICT-BOTH", ["both"])
        card(tx, second, "STRICT-BOTH", ["both"])
        bad = card(tx, first, "STRICT-UNRELATED", ["unrelated"])
        tx.get(Offer, UUID(bad)).name = "Несовпадающий товар"
    page = browser_page
    page.goto("http://testserver/products?tab=match&q=STRICT")
    groups = page.locator("[data-match-group]")
    expect(groups).to_have_count(4)
    expect(page.get_by_text("Совпал артикул", exact=True)).to_have_count(1)
    expect(page.get_by_text("Совпал товарный штрихкод", exact=True)).to_have_count(2)
    expect(page.get_by_text("Совпали артикул и штрихкод", exact=True)).to_have_count(1)
    expect(page.get_by_text("Несовпадающий товар", exact=True)).to_have_count(0)
    groups.nth(0).locator('input[type="radio"]').last.check()
    groups.nth(1).locator('input[type="radio"]').last.check()
    expect(groups.nth(0).locator('input[type="radio"]:checked')).to_have_count(1)
    expect(groups.nth(1).locator('input[type="radio"]:checked')).to_have_count(1)
    assert warehouse.listing(owner, link_state="linked")["total"] == 0
    page.screenshot(path="/tmp/pack-v2-exact-matching-desktop.png", full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path="/tmp/pack-v2-exact-matching-mobile.png", full_page=True)
    barcode_match = groups.filter(has_text="Общий ШК one")
    barcode_match.get_by_role("button", name="Подтвердить", exact=True).click()
    expect(barcode_match).to_have_count(0)
    linked = warehouse.listing(owner, link_state="linked")["items"]
    assert [{entry["article"] for entry in product["cards"]} for product in linked] == [{"STRICT", "BRIDGE"}]


def test_commerce_balances_hover_and_keyboard(browser_page, db):
    from sqlalchemy import select

    from pack_v2.modules.catalog.commerce import import_xml
    from pack_v2.modules.catalog.models import CommerceSettings

    with db.transaction() as tx:
        config = {}
        import_xml(
            tx,
            """<КоммерческаяИнформация><Каталог><Товары>
        <Товар><Ид>test</Ид><Артикул>PF-M02</Артикул><Склад ИдСклада="А" КоличествоНаСкладе="3"/>
        <Склад ИдСклада="Б" КоличествоНаСкладе="4"/></Товар></Товары></Каталог></КоммерческаяИнформация>""".encode(),
            config,
        )
        tx.add(CommerceSettings(id=1, config=config))
        tx.scalar(select(Offer).where(Offer.article == "PF-M02")).balances = {"1": ["Один", 0]}
    page = browser_page
    page.goto("http://testserver/products")
    row = page.locator("[data-product-row]").filter(has_text="Тестовые муфты")
    expect(row.locator(".products-article .products-type")).to_have_text("Обычный")
    buttons = row.locator(".balance-row")
    expect(buttons.first).to_contain_text("7 шт.")
    buttons.first.hover()
    tip = row.locator(".balance-detail:visible")
    expect(tip).to_contain_text("3 шт.")
    expect(tip).to_contain_text("4 шт.")
    page.keyboard.press("Escape")
    expect(tip).to_have_count(0)
    buttons.last.focus()
    page.keyboard.press("Enter")
    expect(tip).to_contain_text("ANEX · Один")
    expect(tip).to_contain_text("0 шт.")
