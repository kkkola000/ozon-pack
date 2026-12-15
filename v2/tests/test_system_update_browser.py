import json
import shutil
from datetime import datetime
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from test_system_update import available
from test_system_update import updater as updater  # noqa: F401

from pack_v2 import __version__
from pack_v2.modules.system_update import protocol
from pack_v2.modules.system_update.diagnostics import MSK


@pytest.fixture
def update_page(updater):
    if not shutil.which("chromium"):
        pytest.skip("System Chromium required")
    client, _, _ = updater
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 390, "height": 844})
        page.on("pageerror", lambda error: errors.append(str(error)))

        def request(route):
            req = route.request
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("http://testserver/**", request)
        yield page
        assert not errors, errors
        browser.close()


def test_owner_checks_updates_runs_and_recovers_progress_after_reload(update_page, updater):
    page = update_page
    _, directory, _ = updater
    page.goto("http://testserver/settings?tab=updates")
    check = page.get_by_role("button", name="Проверить обновления", exact=True)
    install = page.locator("[data-update-install]")
    expect(check).to_be_enabled()
    current = page.locator("[data-current-sha] code")
    candidate = page.locator("[data-available-sha] code")
    checked = page.locator("[data-update-checked]")
    expect(checked).to_be_hidden()
    expect(current).to_be_hidden()
    expect(candidate).to_be_hidden()
    selected = page.locator(".tabs .tab.active").bounding_box()
    assert selected["x"] >= 0 and selected["x"] + selected["width"] <= 390
    expect(install).to_be_disabled()
    check.click()
    expect(page.locator("[data-update-badge]")).to_have_text("Ожидает запуска")
    available(directory)
    state = protocol.read(directory)
    state.update(
        current_version=__version__,
        message="Доступна новая версия",
        log=[{"at": protocol.now(), "text": "<img src=x onerror=alert(1)>"}],
    )
    protocol.write(directory / "status.json", state)
    expect(install).to_be_enabled()
    local_time = datetime.fromisoformat(state["checked_at"]).astimezone(MSK)
    expect(checked).to_be_visible()
    expect(checked).to_have_text(f"Последняя проверка · {local_time:%d.%m.%Y, %H:%M} МСК")
    expect(current).to_have_text("a" * 40)
    expect(candidate).to_have_text("b" * 40)
    expect(candidate).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    expect(page.locator("[data-update-log] img")).to_have_count(0)
    expect(page.locator("[data-update-log]")).to_contain_text("<img src=x")
    page.on("dialog", lambda dialog: dialog.accept())
    install.click()
    expect(page.locator("[data-update-badge]")).to_have_text("Ожидает запуска")
    request = json.loads((directory / "update-request.json").read_text())
    assert request["target"] == "b" * 40
    state = protocol.read(directory)
    state.update(status="running", phase="restarting", current_version="2.0.0a1")
    protocol.write(directory / "status.json", state)
    page.reload()
    expect(page.locator("[data-update-badge]")).to_have_text("Выполняется")
    expect(current).to_be_hidden()
    expect(check).to_be_disabled()
    expect(install).to_be_disabled()
    assert protocol.read(directory)["id"] == request["id"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    state = protocol.read(directory)
    state.update(
        status="succeeded",
        current_commit="b" * 40,
        current_version=__version__,
        maintenance=False,
        message="Панель успешно обновлена",
        safe_to_resume=True,
    )
    protocol.write(directory / "status.json", state)
    expect(page.locator("[data-update-message]")).to_have_text("Панель успешно обновлена")
    expect(current).to_be_visible()
    expect(current).to_have_text(request["target"])
    expect(page.locator("[data-update-candidate]")).to_be_hidden()
    expect(check).to_be_enabled()
    expect(install).to_be_disabled()


def test_lost_request_response_is_reconciled_without_a_second_command(update_page, updater):
    page = update_page
    client, directory, _ = updater
    page.goto("http://testserver/settings?tab=updates")
    bodies = []

    def lose(route):
        if route.request.method != "POST":
            route.fallback()
            return
        req = route.request
        bodies.append(req.post_data_json)
        assert (
            client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer).status_code
            == 202
        )
        route.abort()

    page.route("**/api/v2/system-update", lose)
    page.get_by_role("button", name="Проверить обновления", exact=True).click()
    expect(page.locator("[data-update-retry]")).to_be_visible()
    expect(page.locator("[data-update-retry]")).to_be_hidden(timeout=6000)
    assert len(bodies) == 1 and len(protocol.read(directory)["seen"]) == 1


def test_owner_downloads_the_selected_error_period_on_mobile_width(update_page):
    page = update_page
    page.goto("http://testserver/settings?tab=updates")
    until = page.locator('input[name="until"]').input_value()
    page.locator('input[name="since"]').fill(until)
    with page.expect_download() as result:
        page.get_by_role("button", name="Скачать журнал", exact=True).click()
    download = result.value
    assert download.suggested_filename == f"pack-v2-errors-{until}_{until}.txt"
    assert "Журнал ошибок Pack v2" in Path(download.path()).read_text()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
