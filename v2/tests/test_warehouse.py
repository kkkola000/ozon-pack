"""Warehouse editors and recipes run against PostgreSQL; no live marketplaces."""

from uuid import UUID, uuid4

import pytest
from conftest import PASSWORD, login
from pydantic import SecretStr
from sqlalchemy import func, select
from test_assembly import KONVERT, MUFT, call, opened
from test_assembly import assembly as assembly
from test_catalog import execute
from test_catalog import setup_catalog as setup_catalog
from test_instance_data import pipeline as pipeline
from test_orders import setup_orders as setup_orders

from pack_v2.modules.assembly.models import AssemblyUnit
from pack_v2.modules.catalog.models import CatalogCommand, OfferCode, Product
from pack_v2.shared.errors import Conflict, DomainError, Forbidden


@pytest.fixture
def warehouse(setup_catalog, owner, db):
    catalog, connections, account, remote = setup_catalog
    execute(catalog, owner, account, db)
    return catalog.workspace


def local(workspace, owner, name="Упаковка", codes=("own-pack",)):
    result = workspace.save(owner, uuid4(), name=name, codes=codes)
    return workspace.detail(owner, UUID(result["id"]))


def attach(workspace, owner, card):
    result = workspace.save(
        owner,
        uuid4(),
        offer_id=UUID(card["id"]),
        offer_revision=card["revision"],
        name="",
        use_source_name=True,
        use_source_article=True,
    )
    return workspace.detail(owner, UUID(result["id"]))


def link_entry(card):
    return {
        k: UUID(card[k]) if k in ("id", "product_id") and card[k] else card[k]
        for k in ("id", "revision", "product_id", "product_revision")
    }


def recipe(workspace, owner, offer_code, *, kind="kit", quantity=1):
    card = workspace.find_offers(owner, offer_code)["items"][0]
    product = attach(workspace, owner, card)
    part = local(workspace, owner)
    workspace.composition(
        owner,
        uuid4(),
        UUID(product["id"]),
        product["revision"],
        kind=kind,
        components=[{"id": UUID(part["id"]), "revision": part["revision"], "quantity": quantity}],
    )
    return workspace.detail(owner, UUID(product["id"])), part


def test_local_crud_idempotency_revision_and_code_collision(warehouse, owner, db):
    command = uuid4()
    first = warehouse.save(owner, command, name="Упаковка", codes=["my-label"])
    assert first == warehouse.save(owner, command, name="Упаковка", codes=["my-label"])
    with db.transaction() as tx:
        assert tx.scalar(select(func.count()).select_from(Product)) == 1
        assert tx.scalar(select(func.count()).select_from(CatalogCommand)) == 1
    with pytest.raises(Conflict):
        warehouse.save(owner, command, name="Другое", codes=["my-label"])
    with pytest.raises(Conflict):
        warehouse.save(owner, uuid4(), name="Другое", codes=["my-label"])
    p = warehouse.detail(owner, UUID(first["id"]))
    with pytest.raises(Conflict):
        warehouse.save(owner, uuid4(), product_id=UUID(p["id"]), revision=0, name="Старая версия")
    with pytest.raises(DomainError):
        warehouse.save(owner, uuid4(), name="ЧЗ", codes=["010000000000000021SYNTHETIC-CIS-TEST"])
    with pytest.raises(DomainError):
        warehouse.save(owner, uuid4(), name="Подмена", codes=["OZN-made-up"])


def test_source_fields_and_local_overrides_are_separate(warehouse, setup_catalog, owner, db):
    catalog, _, account, remote = setup_catalog
    card = warehouse.find_offers(owner, MUFT)["items"][0]
    p = attach(warehouse, owner, card)
    assert p["use_source_name"] and p["cards"][0]["id"] == card["id"]
    warehouse.save(
        owner,
        uuid4(),
        product_id=UUID(p["id"]),
        revision=p["revision"],
        name="Складское название",
        article="LOCAL-01",
        codes=["label-local"],
    )
    next(r for r in remote.details if r["id"] == 101)["name"] = "Изменено на площадке"
    execute(catalog, owner, account, db)
    current = warehouse.detail(owner, UUID(p["id"]))
    assert current["name"] == "Складское название" and current["article"] == "LOCAL-01"
    assert current["cards"][0]["name"] == "Изменено на площадке"
    assert current["own_codes"] == ["label-local"] and MUFT in current["cards"][0]["codes"]


def test_grouping_search_suggestions_skip_and_primary(warehouse, setup_catalog, owner, db):
    catalog, connections, account, _ = setup_catalog
    second = connections.create(owner, "Другой", "999", SecretStr("other-key"))
    execute(catalog, owner, second, db)
    found = warehouse.matches(owner)
    assert found["total"] == 1
    warehouse.skip(owner, uuid4(), "PF-M02")
    assert warehouse.matches(owner)["total"] == 0
    assert warehouse.matches(owner, view="skipped")["items"][0]["article"] == "pf-m02"
    warehouse.skip(owner, uuid4(), "PF-M02", undo=True)
    cards = warehouse.find_offers(owner, MUFT)["items"]
    assert len(cards) == 2
    result = warehouse.link(
        owner, uuid4(), entries=[link_entry(c) for c in cards], main_offer_id=UUID(cards[1]["id"])
    )
    p = warehouse.detail(owner, UUID(result["id"]))
    assert p["main_offer_id"] == cards[1]["id"] and len(p["cards"]) == 2
    assert warehouse.matches(owner)["total"] == 0
    assert warehouse.listing(owner)["total"] == 3
    assert warehouse.listing(owner, query=MUFT)["total"] == 1
    assert warehouse.matches(owner, view="linked")["total"] == 1
    stale = cards[0]
    with pytest.raises(Conflict):
        warehouse.link(owner, uuid4(), entries=[link_entry(stale)], main_offer_id=UUID(stale["id"]))
    detached = warehouse.detach(
        owner, uuid4(), UUID(p["id"]), p["revision"], offer_id=UUID(p["main_offer_id"])
    )
    p = warehouse.detail(owner, UUID(detached["id"]))
    assert len(p["cards"]) == 1 and p["main_offer_id"] != cards[1]["id"]


def test_component_quantities_usage_and_nested_recipe_guards(warehouse, owner):
    p = local(warehouse, owner, "Набор", ["whole-set"])
    part = local(warehouse, owner)
    payload = [
        {"id": UUID(part["id"]), "quantity": 2, "revision": part["revision"]},
        {"id": UUID(part["id"]), "quantity": 1, "revision": part["revision"]},
    ]
    warehouse.composition(owner, uuid4(), UUID(p["id"]), p["revision"], kind="set", components=payload)
    p = warehouse.detail(owner, UUID(p["id"]))
    assert p["components"][0]["quantity"] == 3
    assert warehouse.detail(owner, UUID(part["id"]))["used_in"][0]["id"] == p["id"]
    with pytest.raises(DomainError):
        warehouse.composition(
            owner,
            uuid4(),
            UUID(p["id"]),
            p["revision"],
            kind="set",
            components=[{"id": UUID(p["id"]), "quantity": 1}],
        )
    with pytest.raises(Conflict):
        warehouse.composition(
            owner,
            uuid4(),
            UUID(part["id"]),
            part["revision"],
            kind="kit",
            components=[{"code": "new-part", "name": "Новая часть", "quantity": 1}],
        )
    warehouse.composition(
        owner,
        uuid4(),
        UUID(p["id"]),
        p["revision"],
        kind="set",
        components=[{"code": "component-new", "name": "Вкладыш", "quantity": 1}],
    )
    assert warehouse.detail(owner, UUID(p["id"]))["components"][0]["name"] == "Вкладыш"


def test_set_parts_open_order_and_count_each_unit_once(assembly, owner, db):
    workspace = assembly.orders.catalog.workspace
    p, part = recipe(workspace, owner, MUFT, kind="set", quantity=2)
    view = opened(assembly, owner, code="own-pack")
    assert view["scanned"] == 0 and any(i["composition"] for i in view["items"])
    assert next(i for i in view["items"] if i["composition"])["composition"]["parts"][0]["scanned"] == 1
    result = call(assembly, owner, view, "scan", "own-pack")
    assert result["ok"] and result["session"]["scanned"] == 1
    again = call(assembly, owner, result["session"], "scan", "own-pack")
    assert not again["ok"] and again["session"]["scanned"] == 1
    with db.transaction() as tx:
        unit = tx.scalar(select(AssemblyUnit).where(AssemblyUnit.scanned_at.is_not(None)))
        assert unit.scan_progress["parts"][UUID(part["id"]).hex] == 2


def test_kit_requires_main_then_inserts_per_copy_and_keeps_frozen_recipe(assembly, owner, db):
    workspace = assembly.orders.catalog.workspace
    p, part = recipe(workspace, owner, KONVERT, kind="kit", quantity=2)
    view = opened(assembly, owner, code=KONVERT)
    assert view["scanned"] == 0
    denied = call(assembly, owner, view, "scan", MUFT)
    assert not denied["ok"] and denied["code"] == "component_required"
    assert not call(assembly, owner, denied["session"], "verify")["ok"]
    # Edit the next-session recipe while the current session is partially scanned.
    workspace.composition(
        owner,
        uuid4(),
        UUID(p["id"]),
        p["revision"],
        kind="kit",
        components=[{"id": UUID(part["id"]), "quantity": 1}],
    )
    first = call(assembly, owner, denied["session"], "scan", "own-pack")["session"]
    assert first["scanned"] == 0
    result = call(assembly, owner, first, "scan", "own-pack")
    assert result["ok"] and result["session"]["scanned"] == 1
    view = call(assembly, owner, result["session"], "scan", KONVERT)["session"]
    assert view["scanned"] == 1
    view = call(assembly, owner, view, "scan", "own-pack")["session"]
    assert view["scanned"] == 1
    view = call(assembly, owner, view, "scan", "own-pack")["session"]
    assert view["scanned"] == 2
    assert (
        next(i for i in view["items"] if i["article"] == "PF-F02")["composition"]["parts"][0]["scanned"] == 4
    )


def test_whole_set_scan_and_component_commands_are_idempotent(assembly, owner):
    workspace = assembly.orders.catalog.workspace
    recipe(workspace, owner, MUFT, kind="set", quantity=2)
    view = opened(assembly, owner)
    command = uuid4()
    part = call(assembly, owner, view, "scan", "own-pack", command_id=command)
    again = call(assembly, owner, view, "scan", "own-pack", command_id=command)
    assert part["ok"] and again["session"]["revision"] == part["session"]["revision"]
    assert part["session"]["scanned"] == 0
    whole = call(assembly, owner, part["session"], "scan", MUFT)
    assert whole["ok"] and whole["session"]["scanned"] == 1


def test_api_templates_permissions_csrf_and_read_only_gets(
    warehouse, setup_catalog, owner, identity, client, db
):
    catalog, connections, _, remote = setup_catalog
    client.app.state.catalog = catalog
    client.app.state.connections = connections
    login(client)
    csrf = client.get("/api/v2/me").json()["csrf"]
    payload = {"command_id": str(uuid4()), "name": "Новый товар", "codes": ["local-test"]}
    assert client.post("/api/v2/catalog/items", json=payload).status_code == 403
    result = client.post("/api/v2/catalog/items", json=payload, headers={"x-csrf-token": csrf})
    assert result.status_code == 200, result.text
    pid = result.json()["id"]
    before = len(remote.calls)
    for route in [
        "/products",
        "/products?tab=sets",
        "/products?tab=match",
        "/products?tab=match&view=linked",
        f"/products/items/{pid}",
        f"/products/items/{pid}/composition",
        "/products/new",
    ]:
        response = client.get(route)
        assert response.status_code == 200, (route, response.text)
    assert len(remote.calls) == before
    for path in ["/api/v2/catalog/warehouse", "/api/v2/catalog/offers", "/api/v2/catalog/matches"]:
        assert client.get(path).status_code == 200
    with db.transaction() as tx:
        assert tx.scalar(select(func.count()).select_from(CatalogCommand)) == 1
    reader = identity.create_user(owner, "product-reader", PASSWORD, "packer", frozenset({"products"}))
    client.cookies.clear()
    login(client, "product-reader")
    assert client.get(f"/products/items/{pid}").status_code == 200
    csrf = client.get("/api/v2/me").json()["csrf"]
    assert (
        client.patch(
            f"/api/v2/catalog/items/{pid}",
            json={"command_id": str(uuid4()), "revision": 1, "name": "Запрещено"},
            headers={"x-csrf-token": csrf},
        ).status_code
        == 403
    )
    with pytest.raises(Forbidden):
        warehouse.save(reader, uuid4(), name="Нет доступа")


def test_marked_kit_keeps_gtd_cis_and_insert_as_separate_checks(pipeline, owner):
    from instance_remote import GTD, mark
    from test_instance_data import finish_data, open_window, target

    assembly, _, _, _ = pipeline
    workspace = assembly.orders.catalog.workspace
    recipe(workspace, owner, MUFT, kind="kit", quantity=1)
    view = open_window(pipeline, owner, code=MUFT)
    assert view["scanned"] == 0 and view["data"]["pending_unit_id"]
    blocked = call(assembly, owner, view, "scan", "own-pack")
    assert blocked["code"] == "mark_required"
    marked = call(assembly, owner, blocked["session"], "scan", mark())
    assert marked["ok"] and marked["session"]["scanned"] == 0
    gtd = call(assembly, owner, marked["session"], "gtd", UUID(target(marked["session"])), GTD)
    assert gtd["ok"]
    checked = finish_data(pipeline, owner, gtd["session"])
    assert checked["data"]["status"] == "accepted"
    finished = call(assembly, owner, checked, "scan", "own-pack")
    assert finished["ok"] and finished["session"]["scanned"] == 1


def test_cross_card_search_respects_cabinet_but_uses_all_linked_codes(warehouse, setup_catalog, owner, db):
    catalog, connections, first, _ = setup_catalog
    second = connections.create(owner, "Новый", "333", SecretStr("second-test-key"))
    execute(catalog, owner, second, db)
    cards = warehouse.find_offers(owner, MUFT)["items"]
    result = warehouse.link(
        owner, uuid4(), entries=[link_entry(c) for c in cards], main_offer_id=UUID(cards[0]["id"])
    )
    with db.transaction() as tx:
        tx.add(
            OfferCode(
                offer_id=UUID(cards[0]["id"]),
                kind="barcode",
                value="foreign-unique-code",
                origin="marketplace",
            )
        )
    selected = UUID(cards[1]["account_id"])
    found = warehouse.listing(owner, query="foreign-unique-code", account_ids=(selected,))
    assert found["total"] == 1 and found["items"][0]["id"] == result["id"]
    assert found["offer_count"] == 2


def test_merge_requires_explicit_recipe_choice_and_preserves_manual_codes(
    warehouse, setup_catalog, owner, db
):
    catalog, connections, _, _ = setup_catalog
    second = connections.create(owner, "Другой", "444", SecretStr("second-key"))
    execute(catalog, owner, second, db)
    cards = warehouse.find_offers(owner, MUFT)["items"]
    left = attach(warehouse, owner, cards[0])
    right = attach(warehouse, owner, cards[1])
    for product, code in [(left, "left-stock"), (right, "right-stock")]:
        warehouse.save(
            owner,
            uuid4(),
            product_id=UUID(product["id"]),
            revision=product["revision"],
            name=product["name"],
            codes=[code],
        )
    left = warehouse.detail(owner, UUID(left["id"]))
    right = warehouse.detail(owner, UUID(right["id"]))
    part = local(warehouse, owner)
    for p, qty in [(left, 1), (right, 2)]:
        warehouse.composition(
            owner,
            uuid4(),
            UUID(p["id"]),
            p["revision"],
            kind="kit",
            components=[{"id": UUID(part["id"]), "quantity": qty}],
        )
    cards = warehouse.find_offers(owner, MUFT)["items"]
    entries = [link_entry(c) for c in cards]
    with pytest.raises(Conflict):
        warehouse.link(owner, uuid4(), entries=entries, main_offer_id=UUID(cards[0]["id"]))
    merged = warehouse.link(
        owner,
        uuid4(),
        entries=entries,
        main_offer_id=UUID(cards[0]["id"]),
        composition_from=UUID(right["id"]),
    )
    p = warehouse.detail(owner, UUID(merged["id"]))
    assert len(p["cards"]) == 2 and p["components"][0]["quantity"] == 2
    assert set(p["own_codes"]) == {"left-stock", "right-stock"}
    assert len(warehouse.detail(owner, UUID(part["id"]))["used_in"]) == 1


def test_editor_updates_are_fenced_while_open_codes_stay_frozen(assembly, owner):
    workspace = assembly.orders.catalog.workspace
    card = workspace.find_offers(owner, MUFT)["items"][0]
    p = attach(workspace, owner, card)
    p = workspace.detail(owner, UUID(p["id"]))
    workspace.save(
        owner,
        uuid4(),
        product_id=UUID(p["id"]),
        revision=p["revision"],
        name=p["name"],
        codes=["old-stock-code"],
    )
    p = workspace.detail(owner, UUID(p["id"]))
    view = opened(assembly, owner)
    workspace.save(
        owner,
        uuid4(),
        product_id=UUID(p["id"]),
        revision=p["revision"],
        name="Новое название",
        codes=["new-stock-code"],
    )
    assert call(assembly, owner, view, "scan", "new-stock-code")["code"] == "wrong_product"
    old = call(assembly, owner, view, "scan", "old-stock-code")
    assert old["ok"] and old["session"]["scanned"] == 1
    assert next(i for i in old["session"]["items"] if MUFT in i["codes"])["name"] == p["name"]


def test_excluded_article_remains_available_for_undo_without_live_cards(warehouse, owner):
    warehouse.skip(owner, uuid4(), "ARCHIVED-UNKNOWN")
    result = warehouse.matches(owner, view="skipped", query="unknown")
    assert result["total"] == 1 and result["items"][0]["article"] == "archived-unknown"
    assert result["items"][0]["cards"] == []
    warehouse.skip(owner, uuid4(), "ARCHIVED-UNKNOWN", undo=True)
    assert warehouse.matches(owner, view="skipped")["total"] == 0


def test_recipe_snapshot_and_editor_cannot_interleave(warehouse, setup_catalog, owner, db):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event

    catalog, _, _, _ = setup_catalog
    product = attach(warehouse, owner, warehouse.find_offers(owner, MUFT)["items"][0])
    started = Event()

    def edit():
        started.set()
        return warehouse.save(
            owner,
            uuid4(),
            product_id=UUID(product["id"]),
            revision=product["revision"],
            name="Следующая версия",
            codes=["changed-after-snapshot"],
        )

    with ThreadPoolExecutor(max_workers=1) as pool:
        with db.transaction() as tx:
            frozen = catalog.packing_cards(tx, {UUID(product["cards"][0]["id"])})
            future = pool.submit(edit)
            assert started.wait(timeout=5)
            with pytest.raises(TimeoutError):
                future.result(timeout=0.1)
            assert next(iter(frozen.values()))["recipe"]["name"] == product["name"]
        result = future.result(timeout=5)
    assert warehouse.detail(owner, UUID(result["id"]))["name"] == "Следующая версия"


def test_barcode_print_fallback_uses_explicit_main_card(warehouse, setup_catalog, owner, db):
    from sqlalchemy import delete

    catalog, connections, _, _ = setup_catalog
    for client_id in ("555", "556"):
        account = connections.create(owner, "Тест " + client_id, client_id, SecretStr("synthetic-key"))
        execute(catalog, owner, account, db)
    cards = warehouse.find_offers(owner, MUFT)["items"]
    result = warehouse.link(
        owner, uuid4(), entries=[link_entry(c) for c in cards], main_offer_id=UUID(cards[0]["id"])
    )
    with db.transaction() as tx:
        tx.execute(delete(OfferCode).where(OfferCode.offer_id.in_([UUID(c["id"]) for c in cards])))
        tx.add_all(
            [
                OfferCode(
                    offer_id=UUID(cards[0]["id"]), kind="barcode", value="Z-MAIN", origin="marketplace"
                ),
                OfferCode(
                    offer_id=UUID(cards[1]["id"]), kind="barcode", value="A-OTHER", origin="marketplace"
                ),
            ]
        )
    with db.transaction() as tx:
        assert catalog.print_codes(tx, {UUID(cards[2]["id"])}, "OZN")[UUID(cards[2]["id"])] == "Z-MAIN"
    product = warehouse.detail(owner, UUID(result["id"]))
    warehouse.save(
        owner,
        uuid4(),
        product_id=UUID(product["id"]),
        revision=product["revision"],
        name=product["name"],
        codes=["OWN-WAREHOUSE"],
    )
    with db.transaction() as tx:
        assert catalog.print_codes(tx, {UUID(cards[2]["id"])}, "OZN")[UUID(cards[2]["id"])] == "OWN-WAREHOUSE"
