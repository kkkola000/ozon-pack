import io
import shutil
from contextlib import contextmanager

import pytest
from conftest import PASSWORD, login
from openpyxl import Workbook
from playwright.sync_api import expect, sync_playwright

from pack_v2.modules.economics.models import EconomicsReport


def csrf(client):
    return {"X-CSRF-Token": client.get("/api/v2/me").json()["csrf"]}


def save(client, revision, rows, month=12, blocks=None):
    return client.put(
        f"/api/v2/economics/2026/{month}",
        headers=csrf(client),
        json={
            "revision": revision,
            "rows": rows,
            "blocks": blocks,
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
        "rows": [
            {**rows[0], "id": "AA", "block_id": "ZA", "name": "Продажи", "display_name": "Продажи"},
            {**rows[1], "id": "AB", "block_id": "ZB", "display_name": "Логистика"},
        ],
        "blocks": [
            {"id": "ZA", "kind": "income", "title": "Доходы", "amount": 10001},
            {"id": "ZB", "kind": "expense", "title": "Расходы", "amount": 2502},
        ],
    }
    assert save(client, 0, rows).json() == saved.json()
    assert save(client, 0, []).status_code == 409
    page = client.get("/reports/economics?year=2026&month=12")
    assert page.status_code == 200 and "74,99 ₽" in page.text
    november = client.get("/reports/economics?year=2026&month=11")
    assert november.context["report"]["rows"] == []
    assert november.context["chart"] == [None] * 11 + [{"income": 10001, "expense": 2502, "net": 7499}]
    assert save(client, 1, [{**rows[0], "amount": -1}]).status_code == 422
    assert client.put("/api/v2/economics/2026/12", json={"revision": 1, "rows": []}).status_code == 403
    assert save(client, 1, []).json()["revision"] == 2


def test_formulas_and_aliases_link_rows_and_totals_across_blocks_in_one_month(client, owner):
    login(client)
    blocks = [
        {"id": "ZA", "kind": "income", "title": "Доходы"},
        {"id": "ZB", "kind": "expense", "title": "Расходы", "formula": "=ZA*6%"},
        {"id": "AC", "kind": "custom", "title": "Сводка"},
    ]
    rows = [
        {"id": "AA", "block_id": "ZA", "type": "income", "name": "Оплата", "amount": 10001},
        {"id": "AB", "block_id": "AC", "type": "custom", "name": "=AA", "amount": 1},
        {
            "id": "AD",
            "block_id": "AC",
            "type": "custom",
            "name": "Среднее",
            "amount": 0,
            "formula": "=(ZA+ZB)/2",
        },
        {"id": "AE", "block_id": "AC", "type": "custom", "name": "= ZB", "amount": 0},
    ]
    result = save(client, 0, rows, blocks=blocks)
    assert result.status_code == 200, result.text
    saved = result.json()
    assert [block["amount"] for block in saved["blocks"]] == [10001, 600, 15902]
    assert saved["rows"][1]["name"] == "=AA"
    assert saved["rows"][1]["display_name"] == "Оплата"
    assert saved["rows"][3]["display_name"] == "Расходы"
    assert saved["net"] == 9401
    assert save(client, 0, rows, blocks=blocks).json() == saved
    assert save(client, 1, [], blocks=None).status_code == 409
    assert save(client, 0, rows[1:], month=11, blocks=blocks).status_code == 400

    blocks[2]["formula"] = "=AB-AD"
    rows[0].update(name="Новая оплата", amount=20000)
    updated = save(client, 1, rows, blocks=blocks).json()
    assert [block["amount"] for block in updated["blocks"]] == [20000, 1200, 9400]
    assert updated["rows"][1]["display_name"] == "Новая оплата"
    preview = client.post(
        "/api/v2/economics/calculate",
        headers=csrf(client),
        json={
            "rows": [{key: value for key, value in row.items() if key != "type"} for row in rows],
            "blocks": blocks,
        },
    ).json()
    assert preview["errors"] == {}
    assert preview["amounts"] == {cell["id"]: cell["amount"] for cell in updated["rows"] + updated["blocks"]}

    for formula, error in (
        ("=AC", "Циклическая ссылка"),
        ("=1/0", "Деление на ноль"),
        ("=ZZ", "нет поля ZZ"),
    ):
        blocks[2]["formula"] = formula
        rejected = save(client, 2, rows, blocks=blocks)
        assert rejected.status_code == 400 and error in rejected.json()["detail"]
    duplicate = save(client, 2, [{**rows[0], "id": "AC"}], blocks=blocks)
    assert duplicate.status_code == 400 and "повторяется ID" in duplicate.json()["detail"]
    assert client.get("/reports/economics?year=2026&month=12").text.count('data-revision="2"') == 1


def test_legacy_report_rows_get_stable_ids_and_can_be_used_in_formulas(client, owner, db):
    with db.transaction() as tx:
        tx.add(
            EconomicsReport(
                year=2026,
                month=12,
                revision=4,
                rows=[{"type": "income", "name": "Сохранённая выплата", "amount": 20000}],
            )
        )
    login(client)
    url = "/reports/economics?year=2026&month=12"
    page = client.get(url)
    assert page.status_code == 200 and 'data-cell-id="AA"' in page.text
    result = save(
        client,
        4,
        [{"id": "AA", "type": "income", "name": "Сохранённая выплата", "amount": 20000}],
        blocks=[
            {"id": "ZA", "kind": "income", "title": "Доходы"},
            {"id": "ZB", "kind": "expense", "title": "Расходы", "formula": "=AA*6%"},
        ],
    )
    assert result.status_code == 200
    assert result.json()["revision"] == 5
    assert result.json()["net"] == 18800
    assert 'data-cell-id="AA"' in client.get(url).text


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
        client.post("/api/v2/economics/calculate", headers=csrf(client), json={"rows": []}).status_code == 403
    )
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


@contextmanager
def economics_browser(client):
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
        yield page
        browser.close()
        assert not errors


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
def test_annual_chart_for_viewers_uses_resolved_income_and_expense_totals(client, owner, identity):
    identity.create_user(owner, "viewer", PASSWORD, "packer", frozenset({"economics"}))
    login(client)
    blocks = [
        {"id": "ZA", "kind": "income", "title": "Доходы"},
        {"id": "ZB", "kind": "expense", "title": "Расходы", "formula": "=ZA*10%"},
        {"id": "AC", "kind": "custom", "title": "Расчёты"},
    ]
    rows = [
        {"id": "AA", "type": "income", "name": "Ozon", "amount": 10000},
        {"id": "AB", "type": "income", "name": "=AD", "amount": 0},
        {"id": "AD", "type": "custom", "block_id": "AC", "name": "Маркет", "amount": 20000},
        {"id": "AE", "type": "income", "name": "Ozon", "amount": 5000},
    ]
    assert save(client, 0, rows, month=1, blocks=blocks).status_code == 200
    assert save(client, 0, [{"type": "income", "name": "Маркет", "amount": 7000}], month=2).is_success
    assert save(client, 0, [{"type": "expense", "name": "Склад", "amount": 0}], month=4).is_success
    blocks[1].pop("formula")
    assert save(client, 0, [rows[2]], month=5, blocks=blocks).is_success
    assert save(client, 0, [{"type": "expense", "name": "Аренда", "amount": 15050}], month=6).is_success

    client.cookies.clear()
    login(client, "viewer")
    with economics_browser(client) as page:
        page.goto("http://testserver/reports/economics?year=2026&month=1")
        chart = page.locator("[data-economics-chart]")
        details = chart.locator("[data-chart-details]")
        expect(chart).to_be_visible()
        assert chart.bounding_box()["y"] < page.locator(".economics-summary").bounding_box()["y"]
        expect(chart.locator(".economics-months button")).to_have_count(12)
        chart.get_by_role("button", name="Свернуть график").click()
        expect(details).to_be_hidden()
        chart.get_by_role("button", name="Развернуть график").click()
        expect(chart.locator("rect")).to_have_count(4)
        expect(chart.locator("circle")).to_have_count(4)
        expect(chart.locator("polygon")).to_have_count(4)
        for path in ("path.expense", "path.net-line"):
            assert chart.locator(path).get_attribute("d").count("M") == 3
        expect(details.locator("b")).to_have_text(["350,00 ₽", "35,00 ₽", "315,00 ₽"])
        assert "Маркет" not in chart.get_attribute("data-economics-chart")
        assert "=AD" not in chart.get_attribute("data-economics-chart")
        assert "=ZA" not in chart.get_attribute("data-economics-chart")
        chart.get_by_role("button", name="Февраль").hover()
        expect(details.locator("b")).to_have_text(["70,00 ₽", "0,00 ₽", "70,00 ₽"])
        page.set_viewport_size({"width": 390, "height": 844})
        chart.get_by_role("button", name="Март").click()
        expect(details).to_contain_text("Нет данных")
        page.keyboard.press("ArrowRight")
        expect(details).to_contain_text("Апрель")
        expect(details.locator("b")).to_have_text(["0,00 ₽"] * 3)
        chart.get_by_role("button", name="Июнь").click()
        expect(details.locator("b")).to_have_text(["0,00 ₽", "150,50 ₽", "-150,50 ₽"])
        expect(details.locator("[data-chart-net].loss")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(page.locator('[name="month"]')).to_have_value("1")
        page.locator('[name="year"]').select_option("2025")
        expect(page.locator("[data-chart-empty]")).to_be_visible()
        expect(page.locator("[data-chart-body]")).to_be_hidden()


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
def test_browser_edits_and_imports_a_monthly_report(client, owner):
    login(client)
    with economics_browser(client) as page:
        page.goto("http://testserver/pack")
        page.locator(".reports-menu>summary").hover()
        page.get_by_role("link", name="Экономика", exact=True).click()
        expect(page.get_by_role("heading", name="Экономика", exact=True)).to_be_visible()
        card = page.locator(".panel.economics-summary")
        income = card.locator('[data-economics-group="income"]')
        expenses = card.locator('[data-economics-group="expense"]')
        balance = card.get_by_role("region", name="Итог за месяц")
        expect(card.locator("[data-economics-group]")).to_have_count(2)
        left, right, bottom = income.bounding_box(), expenses.bounding_box(), balance.bounding_box()
        assert left["y"] == pytest.approx(right["y"], abs=1)
        assert bottom["y"] >= max(left["y"] + left["height"], right["y"] + right["height"])
        assert bottom["width"] == pytest.approx(left["width"] + right["width"], abs=1)
        pencil = page.get_by_role("button", name="Редактировать отчёт")
        add_income = income.get_by_role("button", name="Добавить строку")
        expect(add_income).to_be_hidden()
        expect(income.locator("[data-block-id-label]")).to_be_hidden()
        pencil.click()
        expect(add_income).to_be_focused()
        add_income.click()
        income.get_by_label("Наименование", exact=True).fill("Выплата")
        income.get_by_label("Сумма, ₽").fill("150,50")
        expect(income.locator("[data-entry-id]")).to_have_text("AA")
        assert income.locator("[data-economics-total]").bounding_box()["y"] == pytest.approx(
            expenses.locator("[data-economics-total]").bounding_box()["y"], abs=1
        )
        page.get_by_role("button", name="Импорт XLSX / CSV").click()
        dialog = page.get_by_role("dialog", name="Импорт таблицы")
        dialog.locator('[name="block_id"]').select_option("ZB")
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
        expect(page.locator("[data-chart-empty]")).to_be_visible()
        page.get_by_role("button", name="Добавить блок").click()
        summary = page.locator('[data-economics-group="custom"]')
        summary.get_by_label("Заголовок блока").fill("Сводка")
        summary.get_by_role("button", name="Добавить строку").click()
        summary.get_by_label("Наименование", exact=True).fill("=AA")
        expect(summary.locator("[data-entry-name-result]")).to_have_text("Выплата")
        expect(summary.locator("[data-economics-total]")).to_contain_text("150,5")
        formula = summary.get_by_label("Формула итога")
        formula.fill("=ZA-ZB")
        expect(summary.locator("[data-economics-total]")).to_contain_text("120,25")
        formula.clear()
        expect(summary.locator("[data-economics-total]")).to_contain_text("150,5")
        page.get_by_role("button", name="Сохранить отчёт").click()
        expect(page.locator("[data-economics-status]")).to_have_text("Отчёт сохранён")
        expect(page.locator("[data-chart-details] b")).to_have_text(["150,50 ₽", "30,25 ₽", "120,25 ₽"])
        expect(page.locator("[data-chart-plot] circle")).to_have_count(1)
        expect(income.get_by_text("Выплата", exact=True)).to_be_visible()
        expect(income.get_by_label("Наименование", exact=True)).to_be_hidden()
        expect(summary.get_by_role("heading", name="Сводка")).to_be_visible()
        expect(summary.locator("[data-entry-id]")).to_be_hidden()
        expect(summary.locator("[data-block-id-label]")).to_be_hidden()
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
        expect(summary.locator("[data-display-name]")).to_have_text("Выплата")
        expect(summary.locator("[data-economics-total]")).to_contain_text("150,5")
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert income.bounding_box()["y"] < expenses.bounding_box()["y"] < balance.bounding_box()["y"]
        assert balance.bounding_box()["y"] < summary.bounding_box()["y"]
        expect(balance.locator("[data-economics-net]")).to_contain_text("120,25")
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


def test_details_are_summed_once_and_participate_in_monthly_formulas(client, owner):
    login(client)
    rows = [
        {
            "id": "AA",
            "type": "income",
            "name": "Выплаты",
            "amount": 999999,
            "details": [
                {"id": "AB", "name": "Первая", "amount": 11001},
                {"id": "AC", "name": "Вторая", "amount": 0, "formula": "=AB*50%"},
            ],
        },
        {
            "id": "AD",
            "type": "expense",
            "name": "Логистика",
            "amount": 0,
            "details": [
                {"id": "AE", "name": "Доставка", "amount": 0, "formula": "=AA*10%"},
                {"id": "AF", "name": "Возвраты", "amount": 820},
            ],
        },
    ]
    blocks = [
        {"id": "ZA", "kind": "income", "title": "Доходы"},
        {"id": "ZB", "kind": "expense", "title": "Расходы"},
        {"id": "AG", "kind": "custom", "title": "Сводка", "formula": "=AC-AE"},
    ]
    saved = save(client, 0, rows, blocks=blocks)
    assert saved.is_success, saved.text
    result = saved.json()
    assert result["income"] == 16502 and result["expense"] == 2470 and result["net"] == 14032
    assert result["rows"][0]["name"] == "Выплаты" and result["rows"][0]["amount"] == 16502
    assert result["rows"][0]["details"][1]["amount"] == 5501
    assert result["blocks"][2]["amount"] == 3851
    assert save(client, 0, rows, blocks=blocks).json() == result
    page = client.get("/reports/economics?year=2026&month=12")
    assert page.context["report"] == result
    assert page.context["chart"][11] == {"income": 16502, "expense": 2470, "net": 14032}
    assert save(client, 0, [{**rows[0], "name": "Другие"}], blocks=blocks[:2]).status_code == 409
    for invalid, message in (
        ({"formula": "=1"}, "по детализации"),
        ({"name": "=AB"}, "по детализации"),
        ({"type": "custom", "block_id": "AG"}, "только в доходах и расходах"),
        ({"details": [{"id": "AA", "name": "Дубль", "amount": 10}]}, "повторяется ID"),
        ({"details": [{"id": "AB", "name": "Цикл", "amount": 0, "formula": "=AA"}]}, "Циклическая"),
    ):
        rejected = save(
            client,
            1,
            [{**rows[0], **invalid}],
            blocks=[*blocks[:2], {"id": "AG", "kind": "custom", "title": "Блок"}],
        )
        assert rejected.status_code == 400 and message in rejected.json()["detail"]
    assert client.get("/reports/economics?year=2026&month=12").context["report"] == result


def test_detail_ids_and_explicit_removal_in_a_simple_monthly_report(client, owner):
    login(client)
    parent = {"type": "income", "name": "Выплаты", "amount": 0}
    detail = {"name": "Первая", "amount": 500}
    row = {**parent, "details": [detail, {"name": "=AB", "amount": 0}]}
    saved = save(client, 0, [row]).json()
    assert saved["rows"][0]["id"] == "AA"
    assert [item["id"] for item in saved["rows"][0]["details"]] == ["AB", "AC"]
    assert saved["rows"][0]["details"][1]["display_name"] == "Первая"
    assert saved["net"] == 1000
    assert save(client, 1, [{**row, "details": [detail]}]).json()["net"] == 500
    previous_editor = {**parent, "id": "AA", "amount": 250}
    assert save(client, 2, [previous_editor]).status_code == 409
    cleared = save(client, 2, [{**previous_editor, "details": []}]).json()
    assert cleared["net"] == 250 and "details" not in cleared["rows"][0]


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
def test_browser_creates_expands_and_edits_income_and_expense_details(client, owner, identity):
    identity.create_user(owner, "detail-reader", PASSWORD, "packer", frozenset({"economics"}))
    login(client)
    assert save(
        client,
        0,
        [
            {"type": "income", "name": "Свои выплаты", "amount": 10000},
            {"type": "expense", "name": "Доставка", "amount": 0, "formula": "=AA*10%"},
        ],
    ).is_success
    url = "http://testserver/reports/economics?year=2026&month=12"
    with economics_browser(client) as page:
        page.goto(url)
        income = page.locator('[data-economics-group="income"]')
        expense = page.locator('[data-economics-group="expense"]')
        edit = page.locator("[data-economics-edit]")
        save_report = page.locator("[data-economics-save]")
        net = page.locator("[data-economics-net]")
        edit.click()
        income.get_by_role("button", name="Добавить детализацию").click()
        expect(income.get_by_label("Сумма позиции, ₽")).to_have_value("100,00")
        expect(income.get_by_label("Сумма, ₽", exact=True)).not_to_be_editable()
        income.get_by_label("Наименование", exact=True).fill("Мой доход")
        income.get_by_label("Описание").fill("Первый платёж")
        income.get_by_role("button", name="Добавить позицию").click()
        income.get_by_label("Описание").last.fill("Доплата")
        income.get_by_label("Сумма позиции, ₽").last.fill("50,25")
        expect(income.get_by_label("Сумма, ₽", exact=True)).to_have_value("150,25")
        expense.get_by_role("button", name="Добавить детализацию").click()
        expect(expense.get_by_label("Сумма позиции, ₽")).to_have_value("=AA*10%")
        expense.get_by_label("Описание").fill("Курьер")
        expect(net).to_contain_text("135,22")
        expect(page.locator('[type="date"]')).to_have_count(0)
        save_report.click()
        expect(page.locator("[data-economics-status]")).to_have_text("Отчёт сохранён")
        expect(income.locator("[data-detail-title]")).to_have_text("Мой доход")
        expect(income.locator("[data-detail-count]")).to_have_text("2")
        expect(income.locator("[data-detail-sum]")).to_contain_text("150,25")
        expect(page.locator("[data-chart-details] b")).to_have_text(["150,25 ₽", "15,03 ₽", "135,22 ₽"])
        page.reload()
        expect(income.get_by_text("Доплата", exact=True)).to_be_hidden()
        income.get_by_role("button", name="Раскрыть все").click()
        expect(income.get_by_text("Доплата", exact=True)).to_be_visible()
        income.get_by_role("button", name="Свернуть все").click()
        expect(income.get_by_text("Доплата", exact=True)).to_be_hidden()
        page.set_viewport_size({"width": 390, "height": 844})
        income.locator("summary").click()
        expect(income.get_by_text("Доплата", exact=True)).to_be_visible()
        edit.click()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        income.get_by_role("button", name="Удалить позицию").last.click()
        expect(net).to_contain_text("90 ₽")
        income.get_by_role("button", name="Удалить позицию").click()
        expect(income.get_by_label("Сумма, ₽", exact=True)).to_be_editable()
        page.once("dialog", lambda confirmation: confirmation.accept())
        page.locator("[data-economics-reset]").click()
        expect(edit).to_be_visible()
        expect(net).to_contain_text("135,22")
    client.cookies.clear()
    login(client, "detail-reader")
    with economics_browser(client) as page:
        page.goto(url)
        expect(page.locator("[data-cell-id], [data-start-details], [data-economics-edit]")).to_have_count(0)
        page.locator('[data-economics-group="expense"] summary').click()
        expect(page.get_by_text("Курьер", exact=True)).to_be_visible()
        expect(page.locator('[data-economics-group="expense"] [data-economics-detail]')).to_contain_text(
            "-15,03"
        )
