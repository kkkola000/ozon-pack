"""Warehouse scans play the appropriate bundled WAV after the panel has a result."""

from datetime import date
from uuid import uuid4

import pytest
from conftest import PASSWORD, login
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
    browser.keyboard.type("ii50082908916")
    browser.keyboard.press("Enter")
    expect(browser.locator("[data-assembly-message].error")).to_contain_text("Скан не засчитан")
    sounds(browser, 308, 308)
    with browser.expect_response(
        lambda response: response.url.endswith("/activate") and response.status == 202
    ):
        job(pipeline)
    assert browser.evaluate("window.scanSounds") == [308, 308]
    job(pipeline)
    product = browser.locator("#assembly-code")
    expect(product).to_be_editable()
    sounds(browser, 308, 308, 241)

    scan(product, "ii50082908916")
    expect(browser.locator("[data-assembly-message].error")).to_contain_text(
        "Сначала отсканируйте все товары"
    )
    expect(browser.locator("[data-assembly-count]")).to_have_text("0 из 3")
    expect(product).to_be_focused()
    sounds(browser, 308, 308, 241, 308)
    scan(product, "SYNTHETIC-WRONG-PRODUCT")
    sounds(browser, 308, 308, 241, 308, 308)
    scan(product, MUFT)
    expect(browser.locator("[data-assembly-count]")).to_have_text("1 из 3")
    sounds(browser, 308, 308, 241, 308, 308, 241)

    browser.get_by_role("button", name="Отменить сборку").click()
    expect(product).not_to_be_visible()
    browser.goto("http://testserver/logs")
    expect(browser.locator(".journal-success").filter(has_text="Сборка отменена")).to_have_css(
        "color", "rgb(36, 112, 71)"
    )
    expect(
        browser.locator(".journal-failure").filter(has_text="Не найдено доступное отправление")
    ).to_have_css("color", "rgb(189, 60, 60)")
    expect(browser.get_by_role("cell", name="Товар отсканирован", exact=True)).to_be_visible()
    expect(
        browser.locator(".journal-failure .code-value").get_by_text("SYNTHETIC-UNKNOWN-SHIPMENT")
    ).to_be_visible()
    expect(browser.locator(".journal-success .code-value")).to_have_count(0)
    browser.goto("http://testserver/logs?q=SYNTHETIC-WRONG-PRODUCT")
    expect(browser.locator(".journal-failure .code-value")).to_have_text("SYNTHETIC-WRONG-PRODUCT")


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
    scan(scanner, "RETURN-101")
    sounds(browser, 308, 241)
    scan(browser.locator("#return-receipt-scan"), MUFT)
    sounds(browser, 308, 241, 241)

    browser.goto("http://testserver/logs")
    expect(browser.locator(".journal-success").filter(has_text="Возврат найден для приёмки")).to_have_count(2)
    expect(
        browser.locator(".journal-failure").filter(has_text="Товар не соответствует возврату.")
    ).to_be_visible()
    expect(browser.locator(".journal-success").filter(has_text="Товар принят")).to_have_count(2)
    expect(browser.locator(".journal-failure").filter(has_text="Сначала отсканируйте")).to_be_visible()
    expect(browser.locator(".journal-failure .code-value")).to_have_text(
        ["SYNTHETIC-WRONG-PRODUCT", "SYNTHETIC-WRONG-PRODUCT", "SYNTHETIC-WRONG-RETURN"]
    )


def test_packer_can_mute_success_without_muting_errors(operations, owner, client, identity, audio_page):
    two_records(operations, owner)
    operations[0].create_daily(owner, uuid4(), date(2026, 11, 28))
    identity.create_user(owner, "scan-packer", PASSWORD, "packer", frozenset({"pack", "returns"}))
    client.cookies.clear()
    login(client, "scan-packer")

    browser = audio_page
    settings = "http://testserver/settings/printing"
    returns = "http://testserver/returns?tab=acceptance"
    browser.goto(settings)
    toggle = browser.get_by_role("checkbox", name="Звук при успешном скане")
    expect(toggle).to_be_checked()
    toggle.uncheck()
    browser.reload()
    expect(toggle).not_to_be_checked()

    success_requests = []

    def record_success_request(request):
        if "scan-success.wav?" in request.url:
            success_requests.append(request.url)

    browser.on("request", record_success_request)
    browser.goto(returns)
    scan(browser.locator("#return-sticker"), "RETURN-100")
    dialog = browser.locator("[data-return-dialog]")
    expect(dialog).to_be_visible()
    product = dialog.locator("#return-receipt-scan")
    scan(product, "SYNTHETIC-WRONG-PRODUCT")
    expect(dialog.locator("[data-return-message]")).to_have_text("Товар не соответствует возврату.")
    sounds(browser, 308)
    scan(product, MUFT)
    expect(dialog.locator("[data-return-message]")).to_have_text("Возврат принят")
    assert browser.evaluate("window.scanSounds") == [308]
    assert not success_requests

    client.cookies.clear()
    login(client)
    browser.goto(settings)
    expect(toggle).to_be_checked()
    client.cookies.clear()
    login(client, "scan-packer")
    browser.goto(settings)
    expect(toggle).not_to_be_checked()
    toggle.check()

    browser.goto(returns)
    scan(browser.locator("#return-sticker"), "RETURN-101")
    expect(dialog).to_be_visible()
    sounds(browser, 241)


@pytest.mark.parametrize("failure", ["slow_resume", "missing_wav", "closed_context"])
def test_sound_preview_recovers_without_changing_preferences(audio_page, failure):
    browser = audio_page
    if failure == "missing_wav":
        browser.route("**/scan-*.wav*", lambda route: route.abort())
    browser.add_init_script(
        """window.AudioContext = class extends AudioContext {
          constructor() {
            super();
            window.testContext = this;
            if (%s) this.suspend();
          }
          async resume() {
            await new Promise(resolve => setTimeout(resolve, 200));
            return super.resume();
          }
        };"""
        % ("true" if failure == "slow_resume" else "false")
    )
    browser.goto("http://testserver/settings/printing")
    toggle = browser.get_by_role("checkbox", name="Звук при успешном скане")
    expect(toggle).to_be_checked()
    browser.get_by_role("button", name="Проверить звук ошибки").click()
    sounds(browser, 308)
    if failure == "closed_context":
        browser.evaluate("window.testContext.close()")
    browser.get_by_role("button", name="Проверить звук успеха").click()
    sounds(browser, 308, 241)
    expect(toggle).to_be_checked()
    assert browser.evaluate("window.testContext.state") == "running"
