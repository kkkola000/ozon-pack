"""XLSX matching is a previewed, atomic and repeatable local catalogue edit."""

import base64
import io
import os
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from conftest import PASSWORD, login
from itsdangerous import TimestampSigner, URLSafeTimedSerializer
from openpyxl import load_workbook
from playwright.sync_api import expect
from pydantic import SecretStr
from sqlalchemy import func, select
from test_assembly import MUFT
from test_catalog import execute
from test_catalog import setup_catalog as setup_catalog  # noqa: F401
from test_warehouse import attach, local
from test_warehouse import warehouse as warehouse  # noqa: F401
from test_warehouse_browser import browser_page as browser_page  # noqa: F401

from pack_v2.modules.catalog import matching_xlsx as xlsx
from pack_v2.modules.catalog.models import CatalogCommand, Offer, OfferCode, Product
from pack_v2.shared.errors import Conflict, DomainError


@pytest.fixture
def sheets(warehouse, setup_catalog, owner, db):
    catalog, connections, first, _ = setup_catalog
    second = connections.create(owner, "Второй кабинет", "987", SecretStr("synthetic-other-key"))
    execute(catalog, owner, second, db)
    return warehouse.matching_table, (first, second)


def edit(data, *, all_groups=False, callback=None):
    book = load_workbook(io.BytesIO(data))
    sheet = book[xlsx.SHEET]
    grouped = set()
    for row in sheet.iter_rows(min_row=2):
        if all_groups or row[5].value == "PF-M02":
            article = row[5].value
            row[0].value = article
            row[7].value = "Нет" if article in grouped else "Да"
            grouped.add(article)
    if callback:
        callback(book, sheet)
    output = io.BytesIO()
    book.save(output)
    book.close()
    return output.getvalue()


def counts(db):
    with db.transaction() as tx:
        return (
            tx.scalar(select(func.count()).select_from(Product)),
            tx.scalar(select(func.count()).select_from(CatalogCommand)),
        )


def test_export_text_and_round_trip_preview_apply_are_idempotent(sheets, owner, db):
    service, _ = sheets
    exported = service.export(owner)
    book = load_workbook(io.BytesIO(exported))
    assert book[xlsx.SHEET]["G2"].data_type == "s"
    assert book[xlsx.SHEET]["I2"].data_type == "s"
    assert book[xlsx.SHEET].column_dimensions["I"].hidden
    assert any("04660291070982" in str(row[6].value) for row in book[xlsx.SHEET].iter_rows(min_row=2))
    book.close()
    unchanged, plan = service.preview(owner, exported)
    assert unchanged["changed"] == 0 and plan is None and unchanged["errors"] == []
    data = edit(exported)
    result, plan = service.preview(owner, data)
    assert result["changed"] == 1 and result["errors"] == [] and counts(db) == (0, 0)
    command = uuid4()
    applied = service.apply(owner, command, plan)
    assert service.apply(owner, command, plan) == applied == service.result(owner, command)
    assert applied["changed_groups"] == 1 and counts(db) == (1, 1)
    repeat, plan = service.preview(owner, data)
    assert repeat["changed"] == 0 and repeat["errors"] == [] and plan is None


def test_previewed_stale_offer_cannot_be_written(sheets, owner, db):
    service, _ = sheets
    _, plan = service.preview(owner, edit(service.export(owner)))
    with db.transaction() as tx:
        tx.get(Offer, UUID(plan["offers"][0]["id"])).revision += 1
    with pytest.raises(Conflict, match="изменились"):
        service.apply(owner, uuid4(), plan)
    assert counts(db) == (0, 0)


def test_export_is_filled_with_all_product_pages_and_preserves_codes(sheets, setup_catalog, owner, db):
    service, (account, _) = sheets
    with db.transaction() as tx:
        for n in range(40):
            offer = Offer(account_id=account, name=f"Товар для таблицы {n}", article=f"TABLE-{n:03d}")
            tx.add(offer)
            tx.flush()
            tx.add(OfferCode(offer_id=offer.id, kind="barcode", value=f"000{n:010d}", origin="marketplace"))
    assert service.warehouse.listing(owner, query="TABLE-")["pages"] == 2
    book = load_workbook(io.BytesIO(service.export(owner, query="TABLE-")))
    rows = list(book[xlsx.SHEET].iter_rows(min_row=2, values_only=True))
    book.close()
    assert len(rows) == 40
    assert {row[4] for row in rows} == {f"Товар для таблицы {n}" for n in range(40)}
    assert {row[5] for row in rows} == {f"TABLE-{n:03d}" for n in range(40)}
    assert {row[6] for row in rows} == {f"000{n:010d}" for n in range(40)}
    assert all(row[0] and row[1] == "Ozon" and row[2] and row[7] == "Да" and row[8] for row in rows)


def test_empty_export_explains_how_to_load_products(sheets, owner):
    service, _ = sheets
    for filters in ({"query": "NO-SUCH-TABLE-PRODUCT"}, {"market": "avito"}):
        with pytest.raises(DomainError, match="Нет товаров для выгрузки"):
            service.export(owner, **filters)


def test_export_filter_keeps_whole_groups_and_splitting_is_reported(sheets, owner):
    service, (first, _) = sheets
    _, plan = service.preview(owner, edit(service.export(owner)))
    service.apply(owner, uuid4(), plan)
    book = load_workbook(io.BytesIO(service.export(owner, account_ids=(first,))))
    mufts = [row for row in book[xlsx.SHEET].iter_rows(min_row=2) if row[5].value == "PF-M02"]
    assert len(mufts) == 2 and len({row[2].value for row in mufts}) == 2
    book.close()

    def split(_, sheet):
        next(row for row in sheet.iter_rows(min_row=2) if row[5].value == "PF-M02")[0].value = "SPLIT"

    data = edit(service.export(owner), callback=split)
    result, plan = service.preview(owner, data)
    assert plan is None and any("разделена" in e["message"] for e in result["errors"])


@pytest.mark.parametrize("kind", ["formula", "duplicate", "no-main", "stale"])
def test_row_errors_never_write(sheets, owner, db, kind):
    service, _ = sheets

    def change(_, sheet):
        selected = [row for row in sheet.iter_rows(min_row=2) if row[5].value == "PF-M02"]
        if kind == "formula":
            selected[0][0].value = "=1+1"
        if kind == "duplicate":
            sheet.append([c.value for c in selected[0]])
        if kind == "no-main":
            for row in selected:
                row[7].value = "Нет"
        if kind == "stale":
            selected[0][9].value = "99999"

    result, plan = service.preview(owner, edit(service.export(owner), callback=change))
    assert result["errors"] and plan is None and counts(db) == (0, 0)
    expected = {
        "formula": "Формулы",
        "duplicate": "повторяется",
        "no-main": "основную",
        "stale": "изменились",
    }[kind]
    assert any(expected in error["message"] for error in result["errors"])


def test_any_apply_failure_rolls_back_previous_groups(sheets, owner, db, monkeypatch):
    service, _ = sheets
    _, plan = service.preview(owner, edit(service.export(owner), all_groups=True))
    assert len(plan["operations"]) == 2
    original = service.warehouse._link_in
    calls = 0

    def fail(tx, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise DomainError("Synthetic failure")
        return original(tx, **kwargs)

    monkeypatch.setattr(service.warehouse, "_link_in", fail)
    with pytest.raises(DomainError, match="Synthetic failure"):
        service.apply(owner, uuid4(), plan)
    assert counts(db) == (0, 0)
    with db.transaction() as tx:
        assert not tx.scalar(select(Offer.id).where(Offer.product_id.is_not(None)).limit(1))


def test_api_preview_apply_receipt_and_tampering(sheets, setup_catalog, owner, client):
    service, _ = sheets
    client.app.state.catalog = setup_catalog[0]
    client.app.state.connections = setup_catalog[1]
    login(client)
    csrf = {"x-csrf-token": client.get("/api/v2/me").json()["csrf"]}
    exported = client.get("/api/v2/catalog/matching-table.xlsx")
    assert exported.status_code == 200 and "attachment" in exported.headers["content-disposition"]
    assert (
        client.post(
            "/api/v2/catalog/matching-table/preview", files={"file": ("matching.xlsx", exported.content)}
        ).status_code
        == 403
    )
    result = client.post(
        "/api/v2/catalog/matching-table/preview",
        files={"file": ("matching.xlsx", edit(exported.content))},
        headers=csrf,
    )
    assert result.status_code == 200 and result.json()["errors"] == []
    payload = {"command_id": str(uuid4()), "token": result.json()["token"]}
    tampered = client.post(
        "/api/v2/catalog/matching-table/apply",
        json={**payload, "token": payload["token"] + "x"},
        headers=csrf,
    )
    assert tampered.status_code == 400
    applied = client.post("/api/v2/catalog/matching-table/apply", json=payload, headers=csrf)
    assert applied.status_code == 200
    assert (
        client.post("/api/v2/catalog/matching-table/apply", json=payload, headers=csrf).json()
        == applied.json()
    )
    assert (
        client.get("/api/v2/catalog/matching-table/commands/" + payload["command_id"]).json()
        == applied.json()
    )
    assert service.result(owner, UUID(payload["command_id"])) == applied.json()


def test_reader_cannot_export_or_upload(sheets, setup_catalog, owner, client, identity):
    client.app.state.catalog = setup_catalog[0]
    identity.create_user(owner, "catalog-reader", PASSWORD, "packer", frozenset({"products"}))
    login(client, "catalog-reader")
    csrf = {"x-csrf-token": client.get("/api/v2/me").json()["csrf"]}
    assert client.get("/api/v2/catalog/matching-table.xlsx").status_code == 403
    assert (
        client.post(
            "/api/v2/catalog/matching-table/preview", headers=csrf, files={"file": ("matching.xlsx", b"x")}
        ).status_code
        == 403
    )


def test_browser_download_preview_and_apply(sheets, browser_page, owner, db, client):
    service, _ = sheets
    page = browser_page
    page.goto("http://testserver/products")
    exports = []

    def exporting(route):
        request = route.request
        response = client.request(request.method, request.url, headers=request.headers)
        exports.append((response.status_code, response.headers.get("content-type"), len(response.content)))
        route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

    page.route("**/api/v2/catalog/matching-table.xlsx**", exporting)
    with page.expect_download() as info:
        page.get_by_role("link", name="Выгрузить таблицу").click()
    assert info.value.suggested_filename.endswith(".xlsx"), (exports, info.value.failure())
    page.get_by_role("button", name="Загрузить таблицу").click()
    dialog = page.locator("[data-matching-dialog]")
    dialog.locator("[data-matching-file]").set_input_files(
        {
            "name": "matching.xlsx",
            "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "buffer": edit(service.export(owner)),
        }
    )
    dialog.get_by_role("button", name="Проверить файл").click()
    expect(dialog.locator("[data-matching-summary]")).to_contain_text("изменений: 1")
    assert counts(db) == (0, 0)
    page.screenshot(path="/tmp/pack-v2-matching-preview.png", full_page=True)
    dialog.get_by_role("button", name="Применить сопоставления").click()
    expect(page.locator("[data-catalog-message]")).to_contain_text("Сопоставления сохранены")
    expect(page.get_by_text("Сопоставлено карточек: 2", exact=True)).to_be_visible()
    assert counts(db) == (1, 1)


@pytest.mark.parametrize("phase", ["before", "after"])
def test_browser_lost_ack_recovers_without_second_apply(sheets, browser_page, owner, client, db, phase):
    service, _ = sheets
    page = browser_page
    page.goto("http://testserver/products")
    page.get_by_role("button", name="Загрузить таблицу").click()
    dialog = page.locator("[data-matching-dialog]")
    dialog.locator("[data-matching-file]").set_input_files(
        {
            "name": "matching.xlsx",
            "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "buffer": edit(service.export(owner)),
        }
    )
    dialog.get_by_role("button", name="Проверить файл").click()
    expect(dialog.locator("[data-matching-apply]")).to_be_enabled()
    sent = []

    def lose(route):
        req = route.request
        sent.append(req.post_data_json["command_id"])
        if phase == "after" or len(sent) > 1:
            result = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            assert result.status_code == 200
        if len(sent) == 1:
            route.abort()
        else:
            route.fulfill(status=result.status_code, headers=dict(result.headers), body=result.content)

    page.route("**/api/v2/catalog/matching-table/apply", lose)
    dialog.get_by_role("button", name="Применить сопоставления").click()
    expect(dialog.get_by_role("button", name="Проверить сохранение")).to_be_enabled()
    page.reload()
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Проверить сохранение").click()
    if phase == "before":
        expect(dialog.get_by_role("button", name="Повторить загрузку")).to_be_enabled()
        dialog.get_by_role("button", name="Повторить загрузку").click()
    expect(page.locator("[data-catalog-message]")).to_contain_text("Сопоставления сохранены")
    assert len(sent) == (1 if phase == "after" else 2) and len(set(sent)) == 1 and counts(db) == (1, 1)


def test_failed_dry_run_rolls_back_earlier_groups(sheets, owner, db, monkeypatch):
    service, _ = sheets
    data = edit(service.export(owner), all_groups=True)
    original = service.warehouse._link_in
    calls = 0

    def fail(tx, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise DomainError("Synthetic preview failure")
        return original(tx, **kwargs)

    monkeypatch.setattr(service.warehouse, "_link_in", fail)
    result, plan = service.preview(owner, data)
    assert plan is None and any("Synthetic preview failure" in e["message"] for e in result["errors"])
    assert counts(db) == (0, 0)


def test_merge_preserves_one_recipe_and_own_codes(sheets, owner):
    service, _ = sheets
    warehouse = service.warehouse
    card = warehouse.find_offers(owner, MUFT)["items"][0]
    product = attach(warehouse, owner, card)
    part = local(warehouse, owner, name="Вложение", codes=("TABLE-INSERT",))
    warehouse.save(
        owner,
        uuid4(),
        product_id=UUID(product["id"]),
        revision=product["revision"],
        name=product["name"],
        codes=["OWN-TABLE-CODE"],
    )
    product = warehouse.detail(owner, UUID(product["id"]))
    warehouse.composition(
        owner,
        uuid4(),
        UUID(product["id"]),
        product["revision"],
        kind="kit",
        components=[{"id": UUID(part["id"]), "revision": part["revision"], "quantity": 2}],
    )
    result, plan = service.preview(owner, edit(service.export(owner)))
    assert result["errors"] == []
    applied = service.apply(owner, uuid4(), plan)
    merged = warehouse.detail(owner, UUID(applied["products"][0]))
    assert merged["composition_kind"] == "kit" and merged["components"][0]["quantity"] == 2
    assert merged["components"][0]["id"] == part["id"] and "OWN-TABLE-CODE" in merged["own_codes"]


def test_two_recipes_need_manual_selection(sheets, owner, db):
    service, _ = sheets
    warehouse = service.warehouse
    for n, card in enumerate(warehouse.find_offers(owner, MUFT)["items"]):
        product = attach(warehouse, owner, card)
        part = local(warehouse, owner, name=f"Вложение {n}", codes=(f"INSERT-{n}",))
        warehouse.composition(
            owner,
            uuid4(),
            UUID(product["id"]),
            product["revision"],
            kind="kit",
            components=[{"id": UUID(part["id"]), "revision": part["revision"], "quantity": 1}],
        )
    before = counts(db)
    result, plan = service.preview(owner, edit(service.export(owner)))
    assert plan is None and any("несколько составов" in e["message"] for e in result["errors"])
    assert counts(db) == before


def test_changed_parent_recipe_blocks_apply(sheets, owner, db):
    service, _ = sheets
    warehouse = service.warehouse
    child = attach(warehouse, owner, warehouse.find_offers(owner, MUFT)["items"][0])
    parent = local(warehouse, owner, name="Родительский набор", codes=("PARENT-TABLE",))
    warehouse.composition(
        owner,
        uuid4(),
        UUID(parent["id"]),
        parent["revision"],
        kind="set",
        components=[{"id": UUID(child["id"]), "revision": child["revision"], "quantity": 1}],
    )
    result, plan = service.preview(owner, edit(service.export(owner)))
    assert result["errors"] == [] and parent["id"] in plan["products"]
    with db.transaction() as tx:
        tx.get(Product, UUID(parent["id"])).revision += 1
    before = counts(db)
    with pytest.raises(Conflict, match="составы изменились"):
        service.apply(owner, uuid4(), plan)
    assert counts(db) == before


@pytest.mark.parametrize("kind", ["not-xlsx", "too-large", "expanded", "rows"])
def test_workbook_bounds(kind):
    data = b"not an archive"
    if kind == "too-large":
        data = b"x" * (xlsx.MAX_BYTES + 1)
    if kind == "expanded":
        buffer = io.BytesIO()
        with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("huge.xml", b"x" * (20 * 1024 * 1024 + 1))
        data = buffer.getvalue()
    if kind == "rows":
        book = load_workbook(io.BytesIO(xlsx.write([])))
        book[xlsx.SHEET].cell(row=xlsx.MAX_ROWS + 2, column=1, value="limit")
        buffer = io.BytesIO()
        book.save(buffer)
        book.close()
        data = buffer.getvalue()
    with pytest.raises(DomainError):
        xlsx.read(data)


def test_large_valid_upload_and_regular_command_limit(sheets, setup_catalog, owner, client):
    service, _ = sheets
    client.app.state.catalog = setup_catalog[0]
    client.app.state.connections = setup_catalog[1]
    book = load_workbook(io.BytesIO(service.export(owner)))
    book["Инструкция"]["A20"] = base64.b64encode(os.urandom(23000)).decode()
    buffer = io.BytesIO()
    book.save(buffer)
    book.close()
    data = buffer.getvalue()
    assert len(data) > 16384
    login(client)
    csrf = {"x-csrf-token": client.get("/api/v2/me").json()["csrf"]}
    result = client.post(
        "/api/v2/catalog/matching-table/preview", files={"file": ("matching.xlsx", data)}, headers=csrf
    )
    assert result.status_code == 200 and result.json()["errors"] == []
    assert client.post("/api/v2/catalog/items", content=b"x" * 17000, headers=csrf).status_code == 413


def test_expired_preview_cannot_apply(sheets, setup_catalog, owner, client, settings):
    service, _ = sheets
    client.app.state.catalog = setup_catalog[0]
    _, plan = service.preview(owner, edit(service.export(owner)))

    class OldSigner(TimestampSigner):
        def get_timestamp(self):
            return super().get_timestamp() - 1900

    token = URLSafeTimedSerializer(
        settings.secret_key.get_secret_value(), salt="pack-v2-matching-table-v1", signer=OldSigner
    ).dumps({"actor": str(owner.id), "plan": plan})
    login(client)
    result = client.post(
        "/api/v2/catalog/matching-table/apply",
        json={"command_id": str(uuid4()), "token": token},
        headers={"x-csrf-token": client.get("/api/v2/me").json()["csrf"]},
    )
    assert result.status_code == 400 and "истекло" in result.json()["detail"]


def test_preview_is_bound_to_its_operator(sheets, setup_catalog, owner, client, identity):
    service, _ = sheets
    client.app.state.catalog = setup_catalog[0]
    login(client)
    data = client.post(
        "/api/v2/catalog/matching-table/preview",
        files={"file": ("matching.xlsx", edit(service.export(owner)))},
        headers={"x-csrf-token": client.get("/api/v2/me").json()["csrf"]},
    ).json()
    identity.create_user(owner, "another-admin", PASSWORD, "admin", frozenset({"products"}))
    client.cookies.clear()
    login(client, "another-admin")
    result = client.post(
        "/api/v2/catalog/matching-table/apply",
        json={"command_id": str(uuid4()), "token": data["token"]},
        headers={"x-csrf-token": client.get("/api/v2/me").json()["csrf"]},
    )
    assert result.status_code == 403


def test_preview_dialog_fits_mobile(sheets, browser_page, owner):
    service, _ = sheets
    page = browser_page
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("http://testserver/products")
    page.get_by_role("button", name="Загрузить таблицу").click()
    dialog = page.locator("[data-matching-dialog]")
    dialog.locator("[data-matching-file]").set_input_files(
        {
            "name": "matching.xlsx",
            "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "buffer": edit(service.export(owner)),
        }
    )
    dialog.get_by_role("button", name="Проверить файл").click()
    expect(dialog.locator("[data-matching-apply]")).to_be_enabled()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    box = dialog.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 390
    page.screenshot(path="/tmp/pack-v2-matching-mobile.png", full_page=True)
