"""Act history and scanner recovery on an independent v2 database."""

from datetime import date
from uuid import UUID, uuid4

import pytest
from alembic import command
from conftest import login
from playwright.sync_api import expect
from psycopg.errors import UndefinedColumn, UniqueViolation
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from test_instance_data import pipeline as pipeline  # noqa: F401
from test_operations import operations as operations  # noqa: F401
from test_operations import return_raw, sync_returns
from test_operations_browser import page as page  # noqa: F401
from test_readiness import ready_pipeline as ready_pipeline  # noqa: F401

from pack_v2.bootstrap.app import SCHEMA_REVISION
from pack_v2.cli import migration_config
from pack_v2.modules.returns.models import ReturnActLine, ReturnRecord


def test_daily_act_without_local_order_can_be_recreated_after_void(operations, owner, db, settings):
    service = operations[0]
    raw = return_raw(posting="not-loaded-in-v2")
    raw["order_id"], raw["order_number"] = 12345678, "12345678-0001"
    operations[2][2].return_rows = [raw]
    record = sync_returns(operations, owner)[0]
    with db.transaction() as tx:
        saved = tx.get(ReturnRecord, UUID(record["id"]))
        assert saved.order_id is None
    day = date(2026, 11, 28)
    first = service.create_daily(owner, uuid4(), day)
    original = service.detail(owner, UUID(first["act_id"]))
    service.change(owner, uuid4(), UUID(first["act_id"]), original["revision"], action="void")
    second = service.create_daily(owner, uuid4(), day)
    assert second["act_id"] != first["act_id"]
    replacement = service.detail(owner, UUID(second["act_id"]))
    assert replacement["total"] == 1 and replacement["sequence"] == original["sequence"] + 1
    history = service.detail(owner, UUID(first["act_id"]))
    assert history["voided_at"] is not None and history["lines"] == original["lines"]
    with db.transaction() as tx:
        assert tx.get(ReturnRecord, UUID(record["id"])).act_id == UUID(second["act_id"])
    with pytest.raises(RuntimeError, match="Replacement act history exists"):
        command.downgrade(migration_config(settings), "0029_return_day")
    with db.transaction() as tx:
        assert tx.scalar(text("SELECT version_num FROM pack_v2.alembic_version")) == SCHEMA_REVISION
    # The same source line may recur in history, but never twice in one act.
    with pytest.raises(IntegrityError):
        with db.transaction() as tx:
            line = tx.scalar(select(ReturnActLine).where(ReturnActLine.act_id == UUID(second["act_id"])))
            tx.add(
                ReturnActLine(
                    account_id=line.account_id,
                    act_id=line.act_id,
                    return_id=line.return_id,
                    source_line_id=line.source_line_id,
                    name=line.name,
                    article=line.article,
                    quantity=line.quantity,
                    references=line.references,
                    posting_number=line.posting_number,
                )
            )


@pytest.mark.parametrize("status", [409, 503])
def test_create_failure_restores_sticker_scanner(operations, owner, page, status):
    sync_returns(operations, owner)
    browser, _ = page
    browser.goto("http://testserver/returns?tab=acceptance&day=2026-11-28")
    scanner = browser.locator("#return-sticker")
    browser.route(
        "**/api/v2/returns/daily-acts",
        lambda route: route.fulfill(status=status, json={"detail": "Создать акт пока не удалось"}),
    )
    browser.get_by_role("button", name="Составить акт", exact=True).click()
    expect(browser.locator("[data-returns-message]")).to_have_text("Создать акт пока не удалось")
    expect(scanner).to_be_editable()
    expect(scanner).to_be_focused()
    scanner.fill("RETURN-100")
    scanner.press("Enter")
    expect(browser.locator("[data-returns-message]")).to_contain_text("ещё не составлен акт")
    expect(scanner).to_be_focused()
    scanner.blur()
    expect(scanner).to_be_focused()
    day = browser.get_by_label("Дата получения", exact=True)
    day.focus()
    expect(day).to_be_focused()


def test_uncertain_product_save_keeps_scanner_editable_and_recovers_same_command(
    operations, owner, page, client
):
    service = operations[0]
    sync_returns(operations, owner)
    made = service.create_daily(owner, uuid4(), date(2026, 11, 28))
    browser, _ = page
    browser.goto("http://testserver/returns?tab=acceptance")
    browser.locator("#return-sticker").fill("RETURN-100")
    browser.locator("#return-sticker").press("Enter")
    dialog = browser.locator("[data-return-dialog]")
    scanner = dialog.locator("[data-return-scan] input")
    commands = []

    def uncertain(route):
        req = route.request
        commands.append(req.post_data_json["command_id"])
        response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
        assert response.status_code == 200
        route.fulfill(status=503, json={"detail": "Ответ не подтверждён"})

    browser.route("**/api/v2/returns/acts/" + made["act_id"], uncertain)
    dialog.get_by_label("Комментарий к товару").fill("Проверено при приёмке")
    scanner.fill("OZN634662543")
    scanner.press("Enter")
    expect(dialog.locator("[data-return-message]")).to_have_text("Ответ не подтверждён")
    expect(scanner).to_be_editable()
    expect(scanner).to_be_focused()
    scanner.fill("another-product")
    scanner.press("Enter")
    expect(dialog.locator("[data-return-message]")).to_contain_text("Сначала проверьте сохранение")
    scanner.fill("OZN634662543")
    scanner.press("Enter")
    expect(dialog.locator("[data-return-message]")).to_have_text("Возврат принят")
    assert len(commands) == 1
    line = service.detail(owner, UUID(made["act_id"]))["lines"][0]
    assert line["scanned"] == 1 and line["note"] == "Проверено при приёмке"


@pytest.mark.parametrize("missing_schema", [False, True])
def test_database_errors_report_reason_without_sql_or_customer_data(
    operations, owner, client, monkeypatch, caplog, missing_schema
):
    login(client)

    def fail(*args, **kwargs):
        if missing_schema:
            raise ProgrammingError("SECRET-SQL", {}, UndefinedColumn("SECRET-CUSTOMER"))
        raise IntegrityError("SECRET-SQL", {}, UniqueViolation("SECRET-CUSTOMER"))

    monkeypatch.setattr(operations[0], "create_daily", fail)
    result = client.post(
        "/api/v2/returns/daily-acts",
        json={
            "command_id": str(uuid4()),
            "day": "2026-11-28",
        },
        headers={"x-csrf-token": client.get("/api/v2/me").json()["csrf"]},
    )
    assert result.status_code == (503 if missing_schema else 409)
    assert "Код ошибки:" in result.json()["detail"]
    assert ("Структура базы v2" in result.text) == missing_schema
    assert ("конфликт данных" in result.text) != missing_schema
    assert f"sqlstate={'42703' if missing_schema else '23505'}" in caplog.text
    assert "SECRET" not in result.text + caplog.text


@pytest.mark.parametrize("width", [390, 1440])
def test_tab_and_account_counters_have_space_and_share_vertical_center(operations, owner, page, width):
    sync_returns(operations, owner)
    browser, _ = page
    browser.set_viewport_size({"width": width, "height": 950})
    browser.goto("http://testserver/returns?tab=acceptance&day=2026-11-28")
    expect(browser.locator("[data-return-preview]")).to_contain_text("можно составить актов: 1")
    counters = browser.evaluate("""() => [...document.querySelectorAll('.returns-tabs a,.returns-accounts a')].map(node => {
      const label=node.querySelector('.returns-label').getBoundingClientRect();
      const counter=node.querySelector('.returns-count').getBoundingClientRect();
      return {gap:counter.left-label.right, delta:Math.abs((label.top+label.bottom-counter.top-counter.bottom)/2)};
    })""")
    assert len(counters) >= 4
    assert all(counter["gap"] >= 9.5 and counter["delta"] <= 0.5 for counter in counters)
    if width > 700:
        preview = browser.locator("[data-return-preview]").bounding_box()
        create = browser.locator("[data-return-daily]").bounding_box()
        assert abs(preview["y"] + preview["height"] / 2 - create["y"] - create["height"] / 2) <= 1
    assert browser.evaluate("document.documentElement.scrollWidth <= innerWidth")
    browser.screenshot(path=f"/tmp/pack-v2-return-counters-{width}.png", full_page=True)
