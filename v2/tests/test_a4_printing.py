"""A4 documents share one-use delivery and retain frozen, permission-scoped contents."""

import base64
import io
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from alembic import command
from conftest import PASSWORD, login
from PIL import Image
from playwright.sync_api import expect
from pypdf import PdfReader
from sqlalchemy import event, select, text
from test_documents import labels as labels
from test_instance_data import pipeline as pipeline
from test_operations import operations as operations
from test_operations import return_raw, sync_returns
from test_printing import printing as printing
from test_printing_browser import print_page as print_page
from test_readiness import ready_pipeline as ready_pipeline
from test_sticker_archive import archive as archive
from test_sticker_archive_browser import archive_page as archive_page

from pack_v2.cli import migration_config
from pack_v2.integrations import product_images
from pack_v2.modules.assembly.sheet import pdf as picking_pdf
from pack_v2.modules.printing import profiles
from pack_v2.modules.printing.models import PrintJob
from pack_v2.modules.returns.models import ReturnAct, ReturnRecord
from pack_v2.shared.document_basis import document_basis
from pack_v2.shared.errors import Conflict, DomainError, Forbidden, NotFound


def setup_a4(printing, owner):
    setup = printing.settings(owner)
    names = {"pack:sheet": "Labels", "returns:sheet": "CZ", "returns:act": "Labels"}
    for row in setup["profiles"]:
        if row["kind"] in names:
            row["printer"] = names[row["kind"]]
    printing.save(owner, setup["revision"], False, False, setup["profiles"])


@pytest.fixture
def sheet_photos(monkeypatch):
    out = io.BytesIO()
    Image.new("RGB", (240, 320), "#885b45").save(out, "JPEG")
    monkeypatch.setattr(product_images, "load", lambda urls: {url: out.getvalue() for url in urls if url})


def act(operations, printing, owner):
    returns = operations[0]
    printing.returns = returns
    rows = sync_returns(operations, owner)
    result = returns.create_act(owner, uuid4(), operations[2][3], datetime.now(UTC).date(), [rows[0]["id"]])
    return UUID(result["act_id"])


def test_frozen_picking_list_is_pdf_idempotent_and_permission_scoped(printing, owner, identity, db, client):
    snapshot = printing.assembly.sheet(owner)
    request = uuid4()
    job = printing.document(owner, request, "pack:sheet", snapshot["basis"])
    assert printing.document(owner, request, "pack:sheet", snapshot["basis"]) == job
    assert job["format"] == "pdf" and job["profile"]["size"] == "a4"
    jid = UUID(job["id"])
    document = printing.file(owner, jid)
    parsed = PdfReader(io.BytesIO(document))
    assert "59511155-0034-1" in parsed.pages[0].extract_text()
    assert "/OpenAction" not in parsed.trailer["/Root"]
    response = client.get(job["url"])
    assert response.status_code == 200 and response.headers["content-type"] == "application/pdf"
    assert response.headers["cache-control"] == "no-store"
    with db.transaction() as tx:
        row = tx.get(PrintJob, jid)
        assert document not in row.encrypted_document
        assert row.label_id is None and not row.product_codes and not row.assignments
    other = identity.create_user(owner, "no-pack", PASSWORD, "packer", frozenset({"returns"}))
    with pytest.raises(Forbidden):
        printing.document(other, uuid4(), "pack:sheet", snapshot["basis"])
    with pytest.raises(NotFound):
        printing.file(other, jid)
    with pytest.raises(Conflict):
        printing.document(owner, uuid4(), "pack:sheet", "0" * 64)
    first = printing.start(owner, jid, UUID(job["dispatch_token"]))
    assert first["dispatch"] and not printing.start(owner, jid, UUID(job["dispatch_token"]))["dispatch"]
    printing.finish(owner, jid, UUID(first["delivery_token"]), "submitted")


def test_return_act_pdf_checks_revision_and_reports_permission(printing, operations, owner, identity, db):
    aid = act(operations, printing, owner)
    with db.transaction() as tx:
        row = tx.get(ReturnAct, aid)
        row.confirmed_at, row.confirmed_by = datetime.now(UTC), owner.id
        row.revision += 1
    detail = operations[0].detail(owner, aid)
    basis = document_basis([detail["id"], detail["revision"]])
    reporter = identity.create_user(owner, "reports-a4", PASSWORD, "packer", frozenset({"reports"}))
    with pytest.raises(Forbidden):
        printing.document(reporter, uuid4(), "returns:act", basis, act_id=aid)
    job = printing.document(reporter, uuid4(), "returns:act", basis, act_id=aid, report=True)
    content = printing.file(reporter, UUID(job["id"]))
    document = PdfReader(io.BytesIO(content))
    assert "Акт №" in document.pages[0].extract_text()
    assert abs(float(document.pages[0].mediabox.width) - 595.28) < 1
    assert abs(float(document.pages[0].mediabox.height) - 841.89) < 1
    with db.transaction() as tx:
        tx.get(ReturnAct, aid).revision += 1
    with pytest.raises(Conflict, match="Акт изменился"):
        printing.start(reporter, UUID(job["id"]), UUID(job["dispatch_token"]))


def test_expiry_discards_content_without_discarding_dispatch_receipt(printing, owner, db):
    snap = printing.assembly.sheet(owner)
    request = uuid4()
    job = printing.document(owner, request, "pack:sheet", snap["basis"])
    jid = UUID(job["id"])
    token = printing.start(owner, jid, UUID(job["dispatch_token"]))["delivery_token"]
    printing.finish(owner, jid, UUID(token), "uncertain")
    with db.transaction() as tx:
        tx.get(PrintJob, jid).expires_at = datetime.now(UTC) - timedelta(seconds=1)
    printing.cleanup_documents(db)
    with db.transaction() as tx:
        row = tx.get(PrintJob, jid)
        assert row.encrypted_document is None and row.state == "uncertain"
    assert printing.document(owner, request, "pack:sheet", snap["basis"])["state"] == "uncertain"


def test_a4_profiles_are_single_and_reject_label_paper():
    for kind in profiles.A4_KINDS:
        with pytest.raises(DomainError):
            profiles.profile(kind, size="58x40")
    rows = profiles.default_profiles()
    expected = {
        "ozon:label",
        "yandex:label",
        "avito:label",
        "wildberries:label",
        "marking:duplicate",
        *profiles.A4_KINDS,
    }
    assert len(rows) == len(expected) and {r["kind"] for r in rows} == expected
    restored = profiles.validate([r for r in rows if r["kind"] not in profiles.A4_KINDS])
    assert len(restored) == len(expected) and {r["kind"] for r in restored} == expected
    with pytest.raises(DomainError):
        profiles.validate(rows + [profiles.profile("pack:sheet", size="a4")])


def test_qz_a4_preserves_photos_and_does_not_repeat_after_reload(printing, owner, print_page, sheet_photos):
    setup_a4(printing, owner)
    page, calls = print_page
    page.goto("/pack/orders-sheet")
    expect(page.get_by_role("button", name="Печать", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Сохранить", exact=True)).to_be_visible()
    assert not calls
    page.locator("[data-print-sheet]").click()
    expect(page.locator("[data-a4-status]")).to_contain_text("Задание отправлено")
    assert len(calls) == 1 and calls[0][0]["printer"] == "Labels"
    assert calls[0][0]["options"]["size"] == {"width": 210, "height": 297}
    packet = calls[0][1][0]
    assert packet["format"] == "pdf"
    printed = PdfReader(io.BytesIO(base64.b64decode(packet["data"])))
    assert "ТОВАР / ОТПРАВЛЕНИЯ" in printed.pages[0].extract_text()
    assert printed.pages[0].images and printed.pages[0].images[0].image.size == (240, 320)
    page.reload()
    expect(page.locator("[data-a4-status]")).to_be_hidden()
    assert len(calls) == 1
    page.locator("[data-print-sheet]").click()
    expect(page.locator("html")).to_have_attribute("data-qz-calls", "1")
    assert len(calls) == 2


def test_picking_list_save_downloads_pdf_without_dispatch_or_print_job(
    printing, owner, print_page, db, sheet_photos
):
    page, calls = print_page
    page.goto("/pack/orders-sheet")
    with page.expect_download() as saved:
        page.get_by_role("button", name="Сохранить", exact=True).click()
    assert saved.value.suggested_filename == "orders-sheet.pdf"
    document = PdfReader(io.BytesIO(Path(saved.value.path()).read_bytes()))
    text = "\n".join(p.extract_text() for p in document.pages)
    assert "Лист заказов" in text and "59511155-0034-1" in text
    assert "ФОТО" in text and "ТОВАР / ОТПРАВЛЕНИЯ" in text
    assert document.pages[0].images and document.pages[0].images[0].image.size == (240, 320)
    assert not calls
    expect(page.locator("[data-a4-status]")).to_have_text("PDF сохранён")
    with db.transaction() as tx:
        assert not list(tx.scalars(select(PrintJob.id)))


@pytest.mark.parametrize("width", [1440, 390])
def test_picking_list_opens_in_dialog_and_keeps_explicit_print_and_pdf(
    printing, owner, print_page, width, sheet_photos
):
    setup_a4(printing, owner)
    page, calls = print_page
    page.set_viewport_size({"width": width, "height": 844})
    requests = []
    page.on("request", lambda req: requests.append(req.url) if "preview=true" in req.url else None)
    page.goto("/pack")
    origin = page.url
    tabs = len(page.context.pages)
    page.get_by_role("link", name="Лист заказов", exact=True).click()
    dialog = page.get_by_role("dialog", name="Лист заказов", exact=True)
    expect(dialog).to_be_visible()
    expect(dialog.locator("tbody tr")).to_have_count(2)
    page.evaluate("document.fonts.ready")
    header_positions = dialog.locator(".picking-sheet table").evaluate("""table => {
      const left=table.getBoundingClientRect().left;
      return [...table.querySelectorAll('th')].map(th => {
        const range=document.createRange();range.selectNodeContents(th);
        return [th.textContent.toUpperCase(),(range.getBoundingClientRect().left-left)*25.4/96];
      });
    }""")
    assert page.url == origin and len(page.context.pages) == tabs and not calls
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(dialog.get_by_role("button", name="Печать", exact=True)).to_be_in_viewport()
    expect(dialog.get_by_role("button", name="Сохранить", exact=True)).to_be_in_viewport()
    dialog.locator(".orders-sheet-content").evaluate("e => e.scrollTop = e.scrollHeight")
    expect(dialog.get_by_role("button", name="Печать", exact=True)).to_be_in_viewport()
    with page.expect_download() as saved:
        dialog.get_by_role("button", name="Сохранить", exact=True).click()
    document = PdfReader(io.BytesIO(Path(saved.value.path()).read_bytes()))
    assert "59511155-0034-1" in "\n".join(p.extract_text() for p in document.pages)
    pdf_positions = {}
    text_x = [0.0]

    def collect_position(operator, operands, cm, tm):
        if operator == b"Td":
            text_x[0] = float(operands[0])

    def collect_heading(text, cm, tm, font, size):
        if text.strip() in {name for name, _ in header_positions}:
            pdf_positions[text.strip()] = text_x[0] * 25.4 / 72 - 12

    document.pages[0].extract_text(visitor_text=collect_heading, visitor_operand_before=collect_position)
    for heading, x in header_positions:
        assert abs(pdf_positions[heading] - x) < 0.7, (heading, pdf_positions, header_positions)
    assert not calls
    dialog.get_by_role("button", name="Печать", exact=True).click()
    expect(dialog.locator("[data-a4-status]")).to_contain_text("Задание отправлено")
    assert len(calls) == 1 and calls[0][0]["printer"] == "Labels"
    assert calls[0][0]["options"]["size"] == {"width": 210, "height": 297}
    printed = PdfReader(io.BytesIO(base64.b64decode(calls[0][1][0]["data"])))
    assert document.pages[0].images[0].data == printed.pages[0].images[0].data
    page.screenshot(path=f"/tmp/ozon-pack-v2-orders-sheet-dialog-{width}.png", full_page=True)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.locator("#assembly-home-code")).to_be_focused()
    page.get_by_role("link", name="Лист заказов", exact=True).click()
    expect(dialog.locator("tbody tr")).to_have_count(2)
    assert len(requests) == 2 and len(calls) == 1
    expect(dialog.locator("[data-a4-status]")).to_be_hidden()
    dialog.get_by_role("button", name="Закрыть лист заказов", exact=True).click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#assembly-home-code")).to_be_focused()


def test_picking_preview_requires_pack_permission_and_uses_the_same_snapshot(
    printing, owner, client, identity
):
    snapshot = printing.assembly.sheet(owner)
    response = client.get("/pack/orders-sheet", params={"preview": True})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert snapshot["basis"] in response.text and "59511155-0034-1" in response.text
    assert "data-a4-print=" in response.text and "<script" not in response.text
    assert (
        client.get("/pack/orders-sheet", params={"preview": True, "account_id": uuid4()}).status_code == 404
    )
    identity.create_user(owner, "reports-only-preview", PASSWORD, "packer", frozenset({"reports"}))
    client.cookies.clear()
    login(client, "reports-only-preview")
    assert client.get("/pack/orders-sheet", params={"preview": True}).status_code == 403


def test_picking_pdf_checks_permissions_scope_and_changed_snapshot(printing, owner, client, identity):
    snapshot = printing.assembly.sheet(owner)
    response = client.get("/pack/orders-sheet.pdf", params={"basis": snapshot["basis"]})
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["cache-control"] == "no-store"
    assert "attachment" in response.headers["content-disposition"]
    assert client.get("/pack/orders-sheet.pdf", params={"basis": "0" * 64}).status_code == 409
    assert client.get("/pack/orders-sheet.pdf", params={"basis": "not-a-basis"}).status_code == 422
    identity.create_user(owner, "reports-only-pdf", PASSWORD, "packer", frozenset({"reports"}))
    client.cookies.clear()
    login(client, "reports-only-pdf")
    assert client.get("/pack/orders-sheet.pdf", params={"basis": snapshot["basis"]}).status_code == 403


def test_picking_pdf_keeps_all_postings_of_a_large_group():
    postings = [f"SYNTH-{n:04}" for n in range(600)]
    snapshot = {
        "scope": "Кабинет ANEX",
        "count": len(postings),
        "rows": [
            {
                "name": "Муфты-рукавицы Анекс",
                "article": "PF-M02",
                "postings": postings,
                "quantity": len(postings),
                "marketplace": "ozon",
                "account_title": "ANEX",
                "warehouses": ["Реутов"],
            }
        ],
    }
    document = PdfReader(io.BytesIO(picking_pdf(snapshot, SimpleNamespace(login="admin"), "06.12.2026")))
    text = "\n".join(page.extract_text() for page in document.pages)
    assert len(document.pages) > 1 and "Муфты-рукавицы" in text and "КОЛ-ВО" in text
    assert all(number in text for number in postings)
    assert all("SYNTH-" in page.extract_text() for page in document.pages)


@pytest.mark.parametrize("missing,fail", [(True, False), (False, True)])
def test_a4_fallback_only_before_dispatch(printing, owner, print_page, missing, fail):
    setup_a4(printing, owner)
    page, calls = print_page
    page.add_init_script(f"window.__qzMissing={str(missing).lower()};window.__qzFail={str(fail).lower()}")
    page.goto("/pack/orders-sheet")
    assert not calls
    page.locator("[data-print-sheet]").click()
    expect(page.locator("[data-a4-status]")).to_contain_text(
        "Открыто окно печати" if missing else "Результат печати не подтверждён"
    )
    assert len(calls) == 1 and calls[0][0]["printer"] == ("browser" if missing else "Labels")
    page.reload()
    expect(page.locator("[data-a4-status]")).to_be_hidden()
    assert len(calls) == 1


def test_return_act_qz_uses_own_a4_profile(printing, operations, owner, print_page):
    setup_a4(printing, owner)
    aid = act(operations, printing, owner)
    page, calls = print_page
    page.goto(f"/returns/acts/{aid}")
    assert not calls
    page.locator("[data-return-note]").first.fill("Актуальный комментарий")
    page.locator("[data-a4-button]").click()
    expect(page.locator("[data-a4-status]")).to_contain_text("Задание отправлено")
    assert len(calls) == 1 and calls[0][1][0]["format"] == "pdf"
    import base64

    document = PdfReader(io.BytesIO(base64.b64decode(calls[0][1][0]["data"])))
    text = document.pages[0].extract_text()
    assert "Актуальный комментарий" in text and "RETURN-100" in text and "ii50082908916" in text


def test_multipage_return_trip_uses_separate_printer(printing, operations, owner, print_page):
    setup_a4(printing, owner)
    printing.returns = operations[0]
    operations[2][2].return_rows = [return_raw(str(i), "ArrivedAtReturnPlace") for i in range(100, 180)]
    sync_returns(operations, owner)
    page, calls = print_page
    page.goto("/returns")
    url = page.url
    trigger = page.locator("[data-orders-sheet]")
    dialog = page.locator("[data-orders-sheet-dialog]")
    trigger.click()
    expect(dialog.locator(".trip-product")).to_have_count(80)
    assert page.url == url and not calls
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()
    trigger.click()
    expect(dialog.locator(".trip-product")).to_have_count(80)
    assert not calls
    dialog.locator("[data-a4-button]").click()
    expect(page.locator("[data-a4-status]")).to_contain_text("Задание отправлено")
    assert len(calls) == 1 and calls[0][0]["printer"] == "CZ"
    import base64

    document = PdfReader(io.BytesIO(base64.b64decode(calls[0][1][0]["data"])))
    assert len(document.pages) >= 2
    assert "Лист получения возвратов" in document.pages[0].extract_text()


def test_storage_failure_requires_explicit_print_click(printing, owner, print_page):
    setup_a4(printing, owner)
    page, calls = print_page
    page.add_init_script("Storage.prototype.getItem = () => { throw Error('Storage disabled'); }")
    page.goto("/pack/orders-sheet")
    expect(page.locator("[data-a4-status]")).to_be_hidden()
    assert not calls
    page.locator("[data-print-sheet]").click()
    expect(page.locator("[data-a4-status]")).to_contain_text("Задание отправлено")
    assert len(calls) == 1
    page.reload()
    expect(page.locator("[data-a4-status]")).to_be_hidden()
    assert len(calls) == 1


def test_document_api_requires_csrf_and_rejects_arbitrary_sources(printing, owner, client):
    spec = {
        "request_id": str(uuid4()),
        "kind": "pack:sheet",
        "basis": printing.assembly.sheet(owner)["basis"],
    }
    url = "/api/v2/printing/document"
    assert client.post(url, json=spec).status_code == 403
    csrf = client.get("/api/v2/me").json()["csrf"]
    headers = {"x-csrf-token": csrf}
    assert (
        client.post(url, json={**spec, "url": "https://localhost/private"}, headers=headers).status_code
        == 422
    )
    assert client.post(url, json={**spec, "report": True}, headers=headers).status_code == 400
    assert client.post(url, json=spec, headers=headers).status_code == 200


def test_status_does_not_load_document_contents(printing, owner, db):
    job = printing.document(owner, uuid4(), "pack:sheet", printing.assembly.sheet(owner)["basis"])
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(db.engine, "before_cursor_execute", capture)
    try:
        assert printing.status(owner, UUID(job["id"]))["state"] == "prepared"
    finally:
        event.remove(db.engine, "before_cursor_execute", capture)
    assert statements and all("encrypted_document" not in s for s in statements)


def test_upgrade_preserves_existing_label_printer_settings(printing, owner, settings, db):
    setup = printing.settings(owner)
    setup["profiles"][0].update(printer="Existing Label Printer", x=2, gap=1)
    printing.save(owner, setup["revision"], True, True, setup["profiles"])
    config = migration_config(settings)
    command.downgrade(config, "0024_operation_retries")
    try:
        with db.transaction() as tx:
            old = tx.scalar(text("SELECT profiles FROM pack_v2.print_settings WHERE id=1"))
            assert len(old) == 4
    finally:
        command.upgrade(config, "head")
    current = printing.settings(owner)
    assert current["profiles"][0]["printer"] == "Existing Label Printer"
    assert current["profiles"][0]["x"] == 2 and current["profiles"][0]["gap"] == 1
    assert current["marking_duplicates"] and current["product_barcodes"]
    a4 = [r for r in current["profiles"] if r["kind"] in profiles.A4_KINDS]
    assert len(a4) == 3 and all(r["size"] == "a4" and not r["printer"] for r in a4)


def test_trip_sync_metadata_does_not_create_a_new_document(printing, operations, owner, db):
    service = operations[0]
    printing.returns = service
    operations[2][2].return_rows = [return_raw("100", "ArrivedAtReturnPlace")]
    rows = sync_returns(operations, owner)
    original = service.trip_snapshot(owner)
    request = uuid4()
    job = printing.document(owner, request, "returns:sheet", original["basis"])
    with db.transaction() as tx:
        row = tx.get(ReturnRecord, UUID(rows[0]["id"]))
        row.observed_at = datetime.now(UTC) + timedelta(minutes=5)
        row.reason = "Неизменённый печатный документ"
    current = service.trip_snapshot(owner)
    assert current["basis"] == original["basis"]
    assert printing.document(owner, request, "returns:sheet", current["basis"])["id"] == job["id"]


def test_landscape_picking_sheet_uses_matching_pdf_and_printer_size(printing, owner, print_page):
    setup_a4(printing, owner)
    setup = printing.settings(owner)
    for row in setup["profiles"]:
        if row["kind"] == "pack:sheet":
            row.update(orientation="landscape", x=2, y=-1)
    printing.save(owner, setup["revision"], False, False, setup["profiles"])
    page, calls = print_page
    page.goto("/pack/orders-sheet")
    page.locator("[data-print-sheet]").click()
    expect(page.locator("[data-a4-status]")).to_contain_text("Задание отправлено")
    config, packets = calls[0]
    assert config["options"]["size"] == {"width": 297, "height": 210}
    assert packets[0]["format"] == "pdf"
    printed = PdfReader(io.BytesIO(base64.b64decode(packets[0]["data"])))
    assert abs(float(printed.pages[0].mediabox.width) - 297 * 72 / 25.4) < 1
    assert abs(float(printed.pages[0].mediabox.height) - 210 * 72 / 25.4) < 1
    assert "Лист заказов" in printed.pages[0].extract_text()


def test_legacy_frozen_html_job_stays_recoverable_without_regeneration(printing, owner, db):
    snap = printing.assembly.sheet(owner)
    command_id = uuid4()
    job = printing.document(owner, command_id, "pack:sheet", snap["basis"])
    legacy = b"<!doctype html><html><body>Legacy frozen picking sheet</body></html>"
    with db.transaction() as tx:
        row = tx.get(PrintJob, UUID(job["id"]))
        row.document_format, row.encrypted_document = "html", printing.box.seal(legacy)
    restored = printing.document(owner, command_id, "pack:sheet", snap["basis"])
    assert restored["format"] == "html" and restored["id"] == job["id"]
    assert printing.html_file(owner, UUID(job["id"])) == legacy
    with db.transaction() as tx:
        assert len(list(tx.scalars(select(PrintJob)))) == 1


def test_return_sheet_keeps_separate_positions_and_photos(sheet_photos):
    from pack_v2.modules.returns.sheet import pdf

    item = dict(name="Коляска", article="AB-05", quantity=2, image_url="https://example.org/photo")
    row = dict(
        posting_number="123-45",
        external_id="RET-1",
        marketplace="ozon",
        account_title="Магазин",
        warehouse="Север",
        items=[item, item],
    )
    page = PdfReader(io.BytesIO(pdf([row]))).pages[0]
    content = page.extract_text()
    assert len(page.images) == 1
    assert "СКЛАД ОТГРУЗКИ" in content
    for value in ("123-45", "RET-1", "Север", "Коляска", "AB-05", "2 шт."):
        assert content.count(value) == 2


def test_return_shipment_warehouse_on_pickup_and_act(operations, owner, db):
    from pack_v2.modules.orders.models import Shipment

    service = operations[0]
    remote = operations[2][2]
    remote.return_rows = [return_raw("100", "ArrivedAtReturnPlace")]
    synced = sync_returns(operations, owner)
    with db.transaction() as tx:
        record = tx.get(ReturnRecord, UUID(synced[0]["id"]))
        tx.get(Shipment, record.shipment_id).warehouse_name = "Север"
    pickup = service.trip_snapshot(owner)["rows"][0]
    assert pickup["warehouse"] == "Север"
    assert pickup["place"] != pickup["warehouse"]
    remote.return_rows = [return_raw()]
    sync_returns(operations, owner)
    act_data = service.create_act(
        owner, uuid4(), operations[2][3], datetime.now(UTC).date(), [UUID(pickup["id"])]
    )["act"]
    assert act_data["lines"][0]["warehouse"] == "Север"
    page = PdfReader(io.BytesIO(service.act_pdf_data(act_data))).pages[0]
    assert "Север" in page.extract_text()
