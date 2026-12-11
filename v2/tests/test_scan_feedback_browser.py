"""Warehouse scans play the appropriate bundled WAV after the panel has a result."""

from datetime import date
from uuid import uuid4

import pytest
from playwright.sync_api import expect
from test_instance_data import MUFT, job
from test_instance_data import pipeline as pipeline
from test_operations import operations as operations
from test_operations_browser import page as page
from test_readiness import ready_pipeline as ready_pipeline
from test_returns_workspace import two_records


@pytest.fixture
def audio_page(page):
    browser, _ = page
    browser.add_init_script("""(() => {
      window.scanSounds = [];
      const start = AudioBufferSourceNode.prototype.start;
      AudioBufferSourceNode.prototype.start = function (...args) {
        start.apply(this, args);
        window.scanSounds.push(Math.round(this.buffer.duration * 1000));
      };
    })();""")
    return browser


def scan(field, code):
    field.fill(code)
    field.press("Enter")


def sounds(browser, *durations):
    browser.wait_for_function(
        "expected => JSON.stringify(window.scanSounds) === JSON.stringify(expected)", arg=list(durations)
    )


def test_assembly_scan_sounds_wait_for_the_first_check_and_follow_product_results(operations, audio_page):
    browser = audio_page
    pipeline = operations[2]
    browser.goto("http://testserver/pack")
    home = browser.locator("#assembly-home-code")
    scan(home, "SYNTHETIC-UNKNOWN-SHIPMENT")
    sounds(browser, 308)
    expect(home).to_be_editable()
    scan(home, "ii50082908916")
    expect(browser.locator("[data-assembly-message]")).to_contain_text("Получаем актуальный состав")
    with browser.expect_response(
        lambda response: response.url.endswith("/activate") and response.status == 202
    ):
        job(pipeline)
    assert browser.evaluate("window.scanSounds") == [308]
    job(pipeline)
    product = browser.locator("#assembly-code")
    expect(product).to_be_editable()
    sounds(browser, 308, 241)

    scan(product, "SYNTHETIC-WRONG-PRODUCT")
    sounds(browser, 308, 241, 308)
    scan(product, MUFT)
    expect(browser.locator("[data-assembly-count]")).to_have_text("1 из 3")
    sounds(browser, 308, 241, 308, 241)


def test_return_sticker_receipt_and_act_scans_play_success_and_error(operations, owner, audio_page):
    service = operations[0]
    two_records(operations, owner)
    act = service.create_daily(owner, uuid4(), date(2026, 11, 28))
    browser = audio_page
    browser.goto("http://testserver/returns?tab=acceptance")
    sticker = browser.locator("#return-sticker")
    scan(sticker, "SYNTHETIC-WRONG-RETURN")
    sounds(browser, 308)
    expect(sticker).to_be_editable()
    scan(sticker, "RETURN-100")
    dialog = browser.locator("[data-return-dialog]")
    expect(dialog).to_be_visible()
    sounds(browser, 308, 241)

    product = dialog.locator("#return-receipt-scan")
    scan(product, "SYNTHETIC-WRONG-PRODUCT")
    expect(dialog.locator("[data-return-message]")).to_have_text("Товар не соответствует возврату.")
    sounds(browser, 308, 241, 308)
    scan(product, MUFT)
    sounds(browser, 308, 241, 308, 241)

    browser.goto(f"http://testserver/returns/acts/{act['act_id']}")
    scanner = browser.locator("#return-scan")
    scan(scanner, "SYNTHETIC-WRONG-PRODUCT")
    sounds(browser, 308)
    scan(scanner, MUFT)
    sounds(browser, 308, 241)
