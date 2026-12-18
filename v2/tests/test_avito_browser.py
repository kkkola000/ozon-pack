"""Browser checks use the same mocked API and PostgreSQL as the integration flow."""

import shutil

import pytest
from avito_remote import BARCODE, POSTING
from playwright.sync_api import expect
from test_avito import flow as flow
from test_avito import opened, until
from test_yandex_browser import browser_page as browser_page


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
def test_avito_account_form_fields_and_printer(browser_page):
    page, errors = browser_page
    page.goto("http://testserver/settings?tab=accounts")
    page.locator("#add-account summary").click()
    form = page.locator("form[action='/settings/accounts']")
    form.locator("select[name='marketplace']").select_option("avito")
    expect(form.locator("[data-account-identifier]")).to_have_text("Client ID")
    expect(form.locator("[data-account-secret]")).to_have_text("Client secret")
    expect(form.locator("input[name='client_id']")).not_to_have_attribute("pattern", "[0-9]+")
    form.locator("select[name='marketplace']").select_option("ozon")
    expect(form.locator("input[name='client_id']")).to_have_attribute("pattern", "[0-9]+")
    page.goto("http://testserver/settings")
    expect(page.get_by_text("Авито: этикетки", exact=True)).to_be_visible()
    assert not errors


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
def test_avito_scanner_and_original_label(flow, owner, browser_page):
    page, errors = browser_page
    session = opened(flow, owner)
    page.goto("http://testserver/pack")
    expect(page.locator("[data-assembly-account]")).to_contain_text("Авито")
    expect(page.locator(".assembly-mark")).to_have_count(0)
    expect(page.get_by_role("button", name="Добавить грузоместо", exact=True)).to_have_count(0)
    scanner = page.locator("#assembly-code")
    scanner.fill(BARCODE)
    scanner.press("Enter")
    expect(page.locator("[data-assembly-count]")).to_have_text("1 из 1")
    expect(page.locator("[data-assembly-message]")).to_contain_text("Авито обрабатывает сборку")
    until(
        flow,
        owner,
        session,
        lambda s: (
            s["readiness"]
            and s["readiness"]["status"] == "accepted"
            and any(label["status"] == "ready" for label in s["labels"])
        ),
    )
    expect(page.locator("[data-assembly-message]")).to_contain_text("Наклейте", timeout=12000)
    scanner.fill(POSTING)
    scanner.press("Enter")
    expect(page.locator("[data-assembly-message]")).to_contain_text("обрабатывает сборку")
    until(flow, owner, session, lambda s: s["status"] == "ready")
    expect(page.locator("[data-assembly-modal]")).to_be_hidden(timeout=12000)
    expect(page.locator("#assembly-home-code")).to_be_focused()
    page.screenshot(path="/tmp/ozon-pack-v2-avito.png", full_page=True)
    page.goto("http://testserver/reports/stickers")
    expect(page.get_by_text(POSTING, exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="Открыть PDF")).to_be_visible()
    assert not errors
