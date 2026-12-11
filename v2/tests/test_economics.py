import io
import shutil

import pytest
from conftest import PASSWORD, login
from openpyxl import Workbook
from playwright.sync_api import expect, sync_playwright


def csrf(client):
    return {"X-CSRF-Token": client.get("/api/v2/me").json()["csrf"]}


def save(client, revision, rows, month=12):
    return client.put(
        f"/api/v2/economics/2026/{month}",
        headers=csrf(client),
        json={
            "revision": revision,
            "rows": rows,
        },
    )


def test_monthly_reports_use_exact_amounts_and_revision_fencing(client, owner):
    login(client)
    rows = [
        {"type": "income", "name": " Продажи ", "amount": 10001},
        {"type": "expense", "name": "Логистика", "amount": 2502},
    ]
    saved = save(client, 0, rows)
    assert saved.status_code == 200
    assert saved.json() == {
        "revision": 1,
        "income": 10001,
        "expense": 2502,
        "net": 7499,
        "rows": [{**rows[0], "name": "Продажи"}, rows[1]],
    }
    assert save(client, 0, rows).json() == saved.json()
    assert save(client, 0, []).status_code == 409
    page = client.get("/reports/economics?year=2026&month=12")
    assert page.status_code == 200 and "74,99 ₽" in page.text
    assert client.get("/reports/economics?year=2026&month=11").text.count("Продажи") == 0
    assert save(client, 1, [{**rows[0], "amount": -1}]).status_code == 422
    assert client.put("/api/v2/economics/2026/12", json={"revision": 1, "rows": []}).status_code == 403
    assert save(client, 1, []).json()["revision"] == 2


def test_economics_read_and_edit_permissions_are_separate(client, owner, identity):
    identity.create_user(owner, "reports-only", PASSWORD, "packer", frozenset({"reports"}))
    identity.create_user(owner, "finance-view", PASSWORD, "packer", frozenset({"economics"}))
    identity.create_user(owner, "finance-edit", PASSWORD, "packer", frozenset({"economics_edit"}))
    login(client, "reports-only")
    assert "/reports/economics" not in client.get("/reports/shipped").text
    assert client.get("/reports/economics").status_code == 403

    client.cookies.clear()
    login(client, "finance-view")
    page = client.get("/reports/economics?year=2026&month=12")
    assert page.status_code == 200 and "data-economics-editor" not in page.text
    assert "data-economics-edit" not in page.text
    assert save(client, 0, []).status_code == 403
    assert (
        client.post(
            "/api/v2/economics/import",
            headers=csrf(client),
            files={"file": ("rows.csv", b"Name,Amount\nTest,1")},
            data={"kind": "income", "name": "A", "amount": "B", "first_row": 2},
        ).status_code
        == 403
    )

    client.cookies.clear()
    login(client, "finance-edit")
    assert "data-economics-editor" in client.get("/reports/economics").text
    assert save(client, 0, [{"type": "expense", "name": "Доставка", "amount": 1}]).status_code == 200


def test_import_previews_selected_sheet_and_csv_mapping_without_saving(client, owner):
    login(client)
    book = Workbook()
    for _ in range(2001):
        book.active.append(["Не тот лист", 3])
    sheet = book.create_sheet("Доходы")
    sheet.append(["Шапка"])
    sheet["AA2"], sheet["B2"] = "Выплата", 1.235
    data = io.BytesIO()
    book.save(data)
    book.close()
    oversized = client.post(
        "/api/v2/economics/import",
        headers=csrf(client),
        files={"file": ("report.xlsx", data.getvalue())},
        data={"kind": "income", "name": "A", "amount": "B", "first_row": 1},
    ).json()
    assert oversized["sheets"] == ["Sheet", "Доходы"] and oversized["error"]
    response = client.post(
        "/api/v2/economics/import",
        headers=csrf(client),
        files={"file": ("report.xlsx", data.getvalue())},
        data={"kind": "income", "name": "AA", "amount": "B", "sheet": 2, "first_row": 2},
    )
    assert response.status_code == 200
    assert response.json() == {
        "sheets": ["Sheet", "Доходы"],
        "invalid_rows": [],
        "rows": [{"type": "income", "name": "Выплата", "amount": 124}],
    }
    response = client.post(
        "/api/v2/economics/import",
        headers=csrf(client),
        files={
            "file": (
                "report.csv",
                'Описание;Сумма\n"Пакеты; коробки";25,50\nПроверить;-1'.encode("utf-8-sig"),
            )
        },
        data={"kind": "expense", "name": "A", "amount": "B", "first_row": 2},
    )
    assert response.json() == {
        "sheets": [],
        "invalid_rows": [3],
        "rows": [{"type": "expense", "name": "Пакеты; коробки", "amount": 2550}],
    }
    assert "Выплата" not in client.get("/reports/economics").text


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
def test_browser_edits_and_imports_a_monthly_report(client, owner):
    login(client)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def route_request(route):
            request = route.request
            result = client.request(
                request.method, request.url, headers=request.headers, content=request.post_data_buffer
            )
            route.fulfill(status=result.status_code, headers=dict(result.headers), body=result.content)

        page.route("http://testserver/**", route_request)
        page.goto("http://testserver/pack")
        page.locator(".reports-menu>summary").hover()
        page.get_by_role("link", name="Экономика", exact=True).click()
        expect(page.get_by_role("heading", name="Экономика", exact=True)).to_be_visible()
        income = page.locator('[data-economics-group="income"]')
        expenses = page.locator('[data-economics-group="expense"]')
        assert income.bounding_box()["y"] == pytest.approx(expenses.bounding_box()["y"], abs=1)
        pencil = page.get_by_role("button", name="Редактировать отчёт")
        add_income = income.get_by_role("button", name="Добавить строку")
        expect(add_income).to_be_hidden()
        pencil.click()
        expect(add_income).to_be_focused()
        add_income.click()
        income.get_by_label("Наименование", exact=True).fill("Выплата")
        income.get_by_label("Сумма, ₽").fill("150,50")
        page.get_by_role("button", name="Импорт XLSX / CSV").click()
        dialog = page.get_by_role("dialog", name="Импорт таблицы")
        dialog.locator('[name="kind"]').select_option("expense")
        dialog.locator('input[type="file"]').set_input_files(
            {
                "name": "expenses.csv",
                "mimeType": "text/csv",
                "buffer": b"Name;Amount\nSupplies;30,25",
            }
        )
        dialog.get_by_role("button", name="Предпросмотр").click()
        expect(dialog.get_by_role("listitem")).to_contain_text("Supplies")
        dialog.get_by_role("button", name="Добавить строки").click()
        expect(page.locator("[data-economics-net]")).to_contain_text("120,25")
        page.get_by_role("button", name="Сохранить отчёт").click()
        expect(page.locator("[data-economics-status]")).to_have_text("Отчёт сохранён")
        expect(income.get_by_text("Выплата", exact=True)).to_be_visible()
        expect(income.get_by_label("Наименование", exact=True)).to_be_hidden()
        expect(pencil).to_be_focused()
        expect(page.locator("[data-economics-net]")).to_contain_text("120,25")
        pencil.click()
        name = income.get_by_label("Наименование", exact=True)
        expect(name).to_have_value("Выплата")
        name.fill("Черновик")
        page.once("dialog", lambda confirmation: confirmation.accept())
        page.get_by_role("button", name="Отмена", exact=True).click()
        expect(income.get_by_text("Выплата", exact=True)).to_be_visible()
        expect(name).to_be_hidden()
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        previous = "11" if page.locator('[name="month"]').input_value() == "12" else "12"
        page.locator('[name="month"]').select_option(previous)
        page.wait_for_url(f"**/reports/economics?month={previous}&year=*")
        expect(page.locator("[data-economics-row]")).to_have_count(0)
        page.goto("http://testserver/settings?tab=staff")
        page.locator("[data-staff-add]").click()
        staff = page.get_by_role("dialog")
        finance_edit = staff.get_by_role("checkbox", name="Редактирование экономики")
        finance_view = staff.get_by_role("checkbox", name="Просмотр экономики")
        finance_edit.check()
        expect(finance_view).to_be_checked()
        finance_view.uncheck()
        expect(finance_edit).not_to_be_checked()
        assert not errors
        browser.close()
