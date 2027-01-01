import json
import shutil
from uuid import uuid4

import pytest
from conftest import PASSWORD, login
from playwright.sync_api import expect, sync_playwright
from test_instance_data import pipeline as pipeline
from test_operations import operations as operations
from test_operations import sync_returns
from test_orders import execute
from test_readiness import ready_pipeline as ready_pipeline


@pytest.fixture
def page(operations, client):
    if not shutil.which("chromium"):
        pytest.skip("System Chromium required")
    login(client)
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))

        def request(route):
            req = route.request
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("https://**", lambda route: route.abort())
        page.route("http://testserver/**", request)
        page.route("https://testserver/**", request)
        yield page, errors
        assert not errors
        context.close()
        browser.close()


def test_staff_ui_creates_and_updates_without_losing_sections(page, client):
    browser, _ = page
    browser.goto("http://testserver/settings?tab=staff")
    browser.get_by_role("button", name="Добавить сотрудника", exact=True).click()
    dialog = browser.locator("[data-staff-dialog]")
    dialog.get_by_label("Логин", exact=True).fill("browser-operator")
    expect(dialog.locator("[name=all_accounts]")).not_to_be_checked()
    dialog.locator("[name=all_accounts]").check()
    dialog.get_by_role("checkbox", name="Сборка", exact=True).check()
    dialog.locator("[name=all_warehouses]").uncheck()
    dialog.locator("[name=warehouse_ids]").first.check()
    dialog.get_by_label("Пароль", exact=True).fill(PASSWORD)
    dialog.get_by_role("button", name="Сохранить", exact=True).click()
    row = browser.get_by_role("row").filter(has_text="browser-operator")
    expect(row).to_be_visible()
    row.get_by_role("button", name="Изменить", exact=True).click()
    expect(dialog.locator("[name=warehouse_ids]").first).to_be_checked()
    dialog.get_by_role("checkbox", name="Журнал", exact=True).check()
    dialog.get_by_role("checkbox", name="Активен", exact=True).uncheck()
    dialog.get_by_role("button", name="Сохранить", exact=True).click()
    expect(browser.get_by_role("row").filter(has_text="browser-operator")).to_contain_text("Отключён")
    browser.screenshot(path="/tmp/ozon-pack-v2-staff.png", full_page=True)


def test_template_picker_and_security_history(page):
    browser, _ = page
    browser.goto("http://testserver/settings?tab=staff")
    browser.locator("[data-template-add]").click()
    template = browser.locator("[data-template-dialog]")
    template.locator("[name=title]").fill("Смена склада")
    template.locator("[name=rights][value=orders]").check()
    template.locator("[type=submit]").click()
    expect(browser.locator("[data-template-edit]")).to_be_visible()
    browser.locator("[data-staff-add]").click()
    form = browser.locator("[data-staff-dialog]")
    form.locator("[data-template-picker]").select_option(label="Смена склада")
    expect(form.locator("[name=sections][value=orders]")).to_be_checked()
    expect(form.locator("[name=sections][value=export]")).not_to_be_checked()
    expect(form.locator("[name=all_accounts]")).not_to_be_checked()
    form.locator("[name=sections][value=orders]").uncheck()
    form.locator("[data-staff-close]").click()
    browser.goto("http://testserver/settings?tab=security")
    expect(browser.get_by_text("Текущий сеанс", exact=True)).to_be_visible()
    browser.get_by_role("link", name="Изменения прав", exact=True).click()
    browser.wait_for_url("**/settings?tab=security&events=rights")
    expect(browser.get_by_text("Вход выполнен", exact=True)).to_have_count(0)
    event = browser.get_by_role("row").filter(has_text="Шаблон создан").first
    event.locator("summary").click()
    expect(event).to_contain_text("Смена склада")
    expect(event).to_contain_text("Заказы")


def test_bulk_ui_recovers_refusal_and_preserves_command_after_network_loss(page, operations, owner):
    browser, _ = page
    assembly, _, _, account = operations[2]
    execute(assembly.orders, owner, account, assembly.db)
    attempts = []
    operation_id = str(uuid4())

    def intercept(route):
        if route.request.url.endswith("/status"):
            route.fulfill(json=[{"status": "succeeded", "id": operation_id}])
        elif route.request.url.endswith("/recheck"):
            route.fulfill(json={"ok": True})
        else:
            attempts.append(json.loads(route.request.post_data))
            if len(attempts) == 1:
                route.fulfill(status=409, json={"detail": "Заказ уже обрабатывается"})
            elif len(attempts) == 2:
                route.abort()
            else:
                route.fulfill(json={"operation_ids": [operation_id]})

    browser.route("**/api/v2/order-operations**", intercept)
    browser.goto("http://testserver/orders?since=2026-01-01&until=2026-12-31")
    browser.locator("[data-operation-shipment]").first.check()
    expect(browser.locator("[data-operation-action]")).to_have_count(0)
    run = browser.locator("[data-operation-run]")
    expect(run).to_have_text("Собрать на площадке")
    run.click()
    expect(browser.locator("[data-operation-notice]")).to_have_text("Заказ уже обрабатывается")
    expect(run).to_have_text("Собрать на площадке")
    run.click()
    expect(run).to_have_text("Проверить результат")
    run.click()
    expect(browser.locator("[data-operation-notice]")).to_contain_text("Готово: 1 из 1")
    expect(run).to_have_text("Собрать на площадке")
    assert all(packet["action"] == "ready" for packet in attempts)
    assert attempts[0]["command_id"] != attempts[1]["command_id"]
    assert attempts[1]["command_id"] == attempts[2]["command_id"]


def test_received_return_scan_confirmation_report_and_print(operations, owner, page):
    sync_returns(operations, owner)
    browser, _ = page
    browser.goto("http://testserver/returns?tab=acceptance")
    browser.get_by_label("Дата получения", exact=True).fill("2026-11-28")
    expect(browser.get_by_role("button", name="Составить акт", exact=True)).to_be_enabled()
    browser.get_by_role("button", name="Составить акт", exact=True).click()
    expect(browser.locator("[data-act-card]")).to_have_count(1)
    browser.get_by_role("link", name="Открыть акт", exact=True).click()
    expect(browser.locator("[data-return-act]")).to_be_visible()
    scanner = browser.locator("#return-scan")
    scanner.fill("OZN634662543")
    scanner.press("Enter")
    expect(browser.locator("[data-return-message]")).to_contain_text("Сначала отсканируйте")
    expect(browser.locator("[data-line-scanned]")).to_have_text("0")
    scanner.fill("RETURN-100")
    scanner.press("Enter")
    scanner = browser.locator("#return-receipt-scan")
    expect(scanner).to_be_focused()
    scanner.fill("OZN634662543")
    scanner.press("Enter")
    expect(browser.locator("[data-return-dialog] [data-return-message]")).to_have_text("Возврат принят")
    expect(browser.locator("[data-return-dialog]")).not_to_be_visible()
    confirm = browser.get_by_role("button", name="Подтвердить акт", exact=True)
    expect(confirm).to_be_enabled()
    browser.screenshot(path="/tmp/ozon-pack-v2-return-act.png", full_page=True)
    confirm.click()
    expect(browser.locator(".return-act[data-return-act]")).to_have_attribute("data-readonly", "true")
    browser.goto("http://testserver/reports/returns")
    expect(browser.get_by_role("link").filter(has_text="№1")).to_have_count(1)
    browser.get_by_role("link").filter(has_text="№1").click()
    expect(browser.locator("[data-return-save]")).to_have_count(0)


def test_bulk_uncertain_result_keeps_reason_and_recovers_original_action(page):
    browser, _ = page
    command_id, operation_id = str(uuid4()), str(uuid4())
    pending = {"command_id": command_id, "action": "labels", "shipment_ids": [str(uuid4())]}
    browser.goto("http://testserver/orders?since=2026-01-01&until=2026-12-31")
    browser.evaluate(
        """pending => sessionStorage.setItem(
      'pack-v2:order-operation:'+document.body.dataset.downloadUser, JSON.stringify(pending)
    )""",
        pending,
    )
    sent = []

    def intercept(route):
        path = route.request.url
        if path.endswith("/status"):
            route.fulfill(
                json=[
                    {
                        "id": operation_id,
                        "status": "uncertain",
                        "posting_number": "123-456-1",
                        "message": "Не подтверждены новые отправления Ozon",
                    }
                ]
            )
        elif path.endswith("/recheck"):
            route.fulfill(json={"ok": True})
        else:
            sent.append(json.loads(route.request.post_data))
            route.fulfill(json={"operation_ids": [operation_id]})

    browser.route("**/api/v2/order-operations**", intercept)
    browser.reload()
    run = browser.locator("[data-operation-run]")
    expect(run).to_have_text("Проверить результат")
    run.click()
    expect(browser.locator("[data-operation-notice]")).to_have_text(
        "Готово: 0 из 1. 123-456-1: Не подтверждены новые отправления Ozon"
    )
    expect(run).to_be_enabled()
    expect(run).to_have_text("Проверить результат")
    assert sent == [pending]
    browser.set_viewport_size({"width": 390, "height": 844})
    assert browser.evaluate("document.documentElement.scrollWidth <= innerWidth")
    browser.screenshot(path="/tmp/ozon-pack-v2-return-mobile.png", full_page=True)


def test_folder_handle_persists_and_is_isolated_between_users(page, client, owner):
    browser, _ = page
    browser.add_init_script(
        "window.showDirectoryPicker = async () => (await navigator.storage.getDirectory()).getDirectoryHandle('Стикеры',{create:true})"
    )
    browser.goto("https://testserver/settings?tab=printing")
    chooser = browser.get_by_role("button", name="Выбрать папку", exact=True)
    expect(chooser).to_be_enabled()
    chooser.click()
    expect(browser.locator("[data-download-folder]")).to_have_value("Стикеры")
    browser.reload()
    expect(browser.locator("[data-download-folder]")).to_have_value("Стикеры")
    assert browser.evaluate(
        "window.PackDownloads.save(new Blob(['%PDF-test-file'],{type:'application/pdf'}),'TEST-LABEL.pdf')"
    )
    assert (
        browser.evaluate(
            "(async () => { const dir = await (await navigator.storage.getDirectory()).getDirectoryHandle('Стикеры'); return (await (await dir.getFileHandle('TEST-LABEL.pdf')).getFile()).text(); })()"
        )
        == "%PDF-test-file"
    )
    client.app.state.identity.create_user(owner, "different-user", PASSWORD, "packer", frozenset({"pack"}))
    client.cookies.clear()
    login(client, "different-user")
    browser.goto("https://testserver/settings/printing")
    expect(browser.locator("[data-download-folder]")).to_have_value("Загрузки браузера")
    assert browser.evaluate("window.PackDownloads.save(new Blob(['%PDF-test-file']),'OTHER.pdf')") is False


def test_return_scan_lost_ack_recovers_receipt_without_second_unit(operations, owner, page, client):
    sync_returns(operations, owner)
    browser, _ = page
    browser.goto("http://testserver/returns?tab=acceptance")
    browser.get_by_label("Дата получения", exact=True).fill("2026-11-28")
    expect(browser.get_by_role("button", name="Составить акт", exact=True)).to_be_enabled()
    browser.get_by_role("button", name="Составить акт", exact=True).click()
    expect(browser.locator("[data-act-card]")).to_have_count(1)
    browser.get_by_role("link", name="Открыть акт", exact=True).click()
    expect(browser.locator("[data-return-act]")).to_be_visible()
    dropped = False

    def lose_ack(route):
        nonlocal dropped
        req = route.request
        response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
        if req.method == "POST" and not dropped and req.post_data_json.get("return_id"):
            dropped = True
            route.abort("failed")
        else:
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

    browser.route("http://testserver/api/v2/returns/acts/*", lose_ack)
    scanner = browser.locator("#return-scan")
    scanner.fill("RETURN-100")
    scanner.press("Enter")
    scanner = browser.locator("#return-receipt-scan")
    expect(scanner).to_be_focused()
    scanner.fill("OZN634662543")
    scanner.press("Enter")
    expect(browser.locator("[data-return-dialog] [data-return-message]")).to_contain_text(
        "Не удалось подтвердить сохранение"
    )
    assert "OZN634662543" not in browser.evaluate("JSON.stringify(sessionStorage)")
    browser.reload()
    browser.locator("#return-scan").fill("RETURN-100")
    browser.locator("#return-scan").press("Enter")
    expect(browser.locator("[data-return-dialog] [data-return-message]")).to_have_text("Возврат принят")
    expect(browser.locator("[data-return-dialog]")).not_to_be_visible()
    expect(browser.locator(".return-act [data-return-line] td").nth(2)).to_have_text("1 / 1")
    expect(browser.get_by_role("button", name="Подтвердить акт", exact=True)).to_be_enabled()


def test_bulk_label_download_progress_and_failure(page, operations, owner):
    browser, _ = page
    assembly, _, _, account = operations[2]
    execute(assembly.orders, owner, account, assembly.db)
    paths = []

    def intercept(route):
        path = route.request.url.split("order-operations/")[1]
        paths.append(path)
        if path == "labels.pdf":
            route.fulfill(content_type="application/pdf", body=b"%PDF-file")
        elif path == "labels/status":
            route.fulfill(json={"ready": 1, "pending": 0, "total": 1})
        elif len(paths) == 1:
            route.fulfill(json={"ready": 0, "pending": 1, "total": 1})
        else:
            route.fulfill(json={"ready": 0, "pending": 0, "total": 1})

    browser.route("**/api/v2/order-operations/**", intercept)
    browser.goto("http://testserver/orders?since=2026-01-01&until=2026-12-31")
    browser.locator("[data-operation-shipment]").first.check()
    button = browser.locator("[data-operation-pdf]")
    with browser.expect_download(timeout=7000) as download:
        button.click()
        expect(button).to_contain_text("Загрузка 0 из 1")
    assert download.value.suggested_filename == "order-labels.pdf"
    expect(button).to_be_enabled()
    button.click()
    expect(browser.locator("[data-operation-notice]")).to_have_text(
        "По некоторым заказам не удалось получить стикеры"
    )
    assert paths == ["labels/prepare", "labels/status", "labels.pdf", "labels/prepare"]
