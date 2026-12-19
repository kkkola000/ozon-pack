"""Real browser acquisition/download flows; no live marketplace calls."""

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from conftest import capture_browser_print, login
from instance_remote import GTD, mark
from playwright.sync_api import expect, sync_playwright
from test_assembly import call
from test_documents import finish_labels, label_job, ready_open, scanned_ready_open
from test_documents import labels as labels
from test_instance_data import KONVERT, MUFT, finish_data
from test_instance_data import pipeline as pipeline
from test_readiness import all_scans, run_ready
from test_readiness import ready_pipeline as ready_pipeline

from pack_v2.cli import worker
from pack_v2.shared.errors import Conflict


@pytest.fixture
def browser_page(client, ready_pipeline, labels):
    assembly = ready_pipeline[0]
    client.app.state.assembly = assembly
    client.app.state.documents = assembly.documents
    client.app.state.connections = assembly.connections
    login(client)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        context = browser.new_context(accept_downloads=True, viewport={"width": 1440, "height": 1000})
        page = context.new_page()

        def route_request(route):
            req = route.request
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("http://testserver/**", route_request)
        page.route("https://**", lambda route: route.abort())
        yield page
        browser.close()


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
def test_invalid_mark_blocks_cached_label_download_pdf_and_print_but_keeps_scanner_active(
    ready_pipeline, labels, owner, identity, db, browser_page
):
    assembly, _, remote, _ = ready_pipeline
    previous = finish_labels(ready_pipeline, owner, scanned_ready_open(ready_pipeline, owner, db))
    assert previous["labels"][0]["status"] == "ready"
    assert call(assembly, owner, previous, "cancel")["ok"]
    number = previous["posting_number"]
    product = next(p for p in remote.contexts[number]["products"] if p["product_id"] == 634662543)
    product["exemplars"][0]["marks"] = [{"mark_type": "mandatory_mark", "mark": ""}]
    with db.transaction() as tx:
        assert assembly.documents.view(tx, [UUID(previous["shipment_id"])])[0]["status"] == "ready"

    page, downloads, document_requests, print_requests = browser_page, [], [], []
    page.on("download", lambda download: downloads.append(download))
    page.on(
        "request",
        lambda request: (
            document_requests.append(request.url) if "/api/v2/documents/labels/" in request.url else None
        ),
    )
    page.on(
        "request",
        lambda request: (
            print_requests.append(request.url) if "/api/v2/printing/assembly/" in request.url else None
        ),
    )
    started = datetime(2026, 12, 8, 12, tzinfo=UTC)
    page.clock.install(time=started)
    page.clock.pause_at(started + timedelta(seconds=1))
    page.goto("http://testserver/pack")
    page.keyboard.type(MUFT)
    page.keyboard.press("Enter")
    expect(page.locator("[data-assembly-modal]")).to_be_visible()
    worker(assembly.db, identity, once=True, orders=assembly.orders, orders_minutes=0, assembly=assembly)
    page.clock.run_for(600)
    expect(page.locator("[data-assembly-message]")).to_contain_text("код маркировки")
    scanner = page.locator("#assembly-code")
    expect(scanner).to_be_editable()
    expect(scanner).to_be_focused()
    expect(page.locator("[data-label-print-all]")).to_have_count(0)
    expect(page.locator("[data-label-download-all]")).to_have_count(0)
    expect(page.get_by_role("link", name="Открыть PDF", exact=True)).to_have_count(0)
    current = assembly.current(owner)
    assert current["status"] == "blocked" and current["labels"] == [] and current["scanned"] == 0
    with db.transaction() as tx, pytest.raises(Conflict, match="Печать недоступна"):
        assembly.printing_context(tx, owner, UUID(current["id"]))
    with pytest.raises(Conflict, match="Печать недоступна"):
        assembly.labels_zip(owner, UUID(current["id"]))
    assert not downloads and not document_requests and not print_requests

    page.keyboard.type(MUFT)
    page.keyboard.press("Enter")
    expect(scanner).not_to_be_editable()  # Only while the new requirements request is in progress.
    assert assembly.current(owner)["revision"] > current["revision"]


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
@pytest.mark.parametrize("storage_disabled", [False, True])
def test_automatic_download_once_does_not_interrupt_chz_gtd_or_final_scan(
    labels, ready_pipeline, owner, db, browser_page, storage_disabled
):
    page = browser_page
    capture_browser_print(page)
    if storage_disabled:
        page.add_init_script(
            "Storage.prototype.setItem = function() { throw new DOMException('Storage unavailable', 'QuotaExceededError'); };"
        )
    errors, downloads = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("download", lambda download: downloads.append(download))
    view = ready_open(ready_pipeline, owner, db)
    page.goto("http://testserver/pack")
    expect(page.locator("[data-assembly-count]")).to_have_text("1 из 3")
    expect(page.get_by_role("link", name="Открыть PDF", exact=True)).to_have_count(0)
    assert not downloads and not labels.calls
    scanner = page.locator("#assembly-code")
    scanner.fill(mark())
    scanner.press("Enter")
    expect(page.locator("[data-assembly-message]")).to_have_text(
        "Честный знак сохранён. Ожидаем подтверждения Ozon"
    )
    gtd = page.locator("[data-gtd-unit]")
    gtd.fill(GTD)
    gtd.press("Enter")
    expect(page.locator("[data-assembly-message]")).to_have_text("Проверяем данные экземпляров на площадке")
    finish_data(ready_pipeline, owner, view)
    expect(page.locator(".assembly-mark.accepted")).to_have_count(1, timeout=12000)
    for count in (2, 3):
        scanner.fill(KONVERT)
        scanner.press("Enter")
        expect(page.locator("[data-assembly-count]")).to_have_text(f"{count} из 3")
    expect(page.locator("[data-assembly-message]")).to_contain_text("Ozon обрабатывает сборку", timeout=12000)
    with page.expect_download(timeout=12000) as result:
        # The existing marketplace readiness check can run alongside the label task.
        for _ in range(3):
            label_job(ready_pipeline)
        expect(page.get_by_role("link", name="Открыть PDF", exact=True)).to_be_visible(timeout=12000)
    file = result.value
    assert Path(file.path()).read_bytes() == labels.file
    assert view["posting_number"] in file.suggested_filename
    if not storage_disabled:
        page.reload()
        expect(page.get_by_role("link", name="Открыть PDF", exact=True)).to_be_visible()
    assert len(downloads) == 1
    with page.expect_download() as manual:
        page.get_by_role("button", name="Скачать стикер", exact=True).click()
    assert Path(manual.value.path()).read_bytes() == labels.file
    scanner.fill("ii50082908916")
    scanner.press("Enter")
    expect(page.locator("[data-assembly-message]")).to_contain_text("Ozon обрабатывает сборку")
    run_ready(ready_pipeline)
    expect(page.locator("[data-assembly-modal]")).to_be_hidden(timeout=12000)
    expect(page.locator("#assembly-home-code")).to_be_focused()
    assert len(downloads) == 2 and not errors
    assert len(labels.tasks) == 1 and not ready_pipeline[2].ship_calls
    assert ready_pipeline[0].session(owner, UUID(view["id"]))["status"] == "ready"
    stored = page.evaluate("JSON.stringify(sessionStorage)")
    assert mark() not in stored and GTD not in stored and "%PDF" not in stored
    page.screenshot(path="/tmp/ozon-pack-v2-label-desktop.png", full_page=True)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.screenshot(path="/tmp/ozon-pack-v2-label-mobile.png", full_page=True)


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
def test_deferred_label_appears_and_downloads_after_confirmed_readiness(
    labels, ready_pipeline, owner, browser_page
):
    page = browser_page
    view = all_scans(ready_pipeline, owner)
    page.goto("http://testserver/pack")
    expect(page.get_by_role("button", name="Скачать стикер", exact=True)).to_have_count(0)
    expect(page.locator("[data-assembly-message]")).to_contain_text("Ozon обрабатывает сборку")
    run_ready(ready_pipeline)
    run_ready(ready_pipeline)
    finish_labels(ready_pipeline, owner, view)
    with page.expect_download(timeout=12000) as result:
        expect(page.locator("[data-assembly-message]")).to_contain_text("Наклейте", timeout=12000)
    assert Path(result.value.path()).read_bytes() == labels.file
    expect(page.get_by_role("link", name="Открыть PDF", exact=True)).to_be_visible()
    assert len(ready_pipeline[2].ship_calls) == 1


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
@pytest.mark.parametrize("pending_label", [False, True])
def test_slow_barcode_download_survives_final_sticker_scan(
    labels, ready_pipeline, owner, db, browser_page, client, monkeypatch, pending_label
):
    from pypdf import PdfReader
    from test_printing import configure

    configure(client.app.state.printing, owner, product=True)
    view = finish_labels(ready_pipeline, owner, scanned_ready_open(ready_pipeline, owner, db))
    documents = ready_pipeline[0].documents
    original_view = documents.view

    def processing(*args, **kwargs):
        return [dict(label, status="processing", url=None) for label in original_view(*args, **kwargs)]

    if pending_label:
        monkeypatch.setattr(documents, "view", processing)
    page = browser_page
    capture_browser_print(page)
    page.add_init_script("""
        const originalFetch = window.fetch;
        window.fetch = async (...args) => {
            const response = await originalFetch(...args);
            if (String(args[0]).endsWith('/pdf?download=true')) {
                document.body.dataset.labelHeld = "yes";
                await new Promise(resolve => window.releaseLabel = resolve);
            }
            return response;
        };
    """)
    page.goto("http://testserver/pack")
    if not pending_label:
        expect(page.locator("body")).to_have_attribute("data-label-held", "yes", timeout=6000)
    expect(page.locator("[data-assembly-message]")).to_contain_text("Ozon обрабатывает сборку")
    run_ready(ready_pipeline)
    scanner = page.locator("#assembly-code")
    scanner.fill("ii50082908916")
    scanner.press("Enter")
    expect(page.locator("[data-assembly-message]")).to_contain_text("Ozon обрабатывает сборку")
    run_ready(ready_pipeline)
    expect(page.locator("[data-assembly-modal]")).to_be_hidden(timeout=12000)
    if pending_label:
        monkeypatch.setattr(documents, "view", original_view)
        expect(page.locator("body")).to_have_attribute("data-label-held", "yes", timeout=6000)
    with page.expect_download(timeout=3000) as result:
        page.evaluate("window.releaseLabel()")
    assert view["posting_number"] in result.value.suggested_filename
    pages = PdfReader(result.value.path()).pages
    assert len(pages) == 4
    assert all(page.extract_text() for page in pages[:-1])
