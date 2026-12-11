"""Assembly filters/counts, read-only A4 sheet and packer-scoped refresh."""

import re
from datetime import datetime, time, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from conftest import PASSWORD, login
from sqlalchemy import select
from test_assembly import assembly as assembly
from test_assembly import call, complete, opened
from test_instance_data import pipeline as pipeline
from test_orders import execute, posting
from test_orders import setup_orders as setup_orders
from test_readiness import all_scans, run_ready
from test_readiness import ready_pipeline as ready_pipeline

from pack_v2.modules.assembly.board import sheet_rows
from pack_v2.modules.assembly.models import AssemblySession
from pack_v2.shared.errors import Conflict, Forbidden, NotFound


def bind(client, assembly):
    client.app.state.assembly = assembly
    client.app.state.connections = assembly.connections


def test_board_has_both_market_statuses_products_and_no_fifty_order_limit(assembly, owner, db):
    remote = assembly.connections.reader_factory.__self__
    remote.postings = [posting()] + [
        posting(
            f"SYNTH-{n:04d}",
            status="awaiting_deliver" if n % 2 else "awaiting_packaging",
            substatus="awaiting_deliver" if n % 2 else "awaiting_packaging",
            tracking_number=f"TRACK{n}",
            scanit=f"iiSYNTH{n}",
            barcodes={"upper_barcode": f"SYNTH-{n:04d}", "lower_barcode": f"TRACK{n}"},
            parent_posting_number=None,
            related_postings={"related_posting_numbers": []},
        )
        for n in range(54)
    ]
    account = assembly.connections.account_labels(owner, section="pack")[0].id
    execute(assembly.orders, owner, account, db)
    before = len(remote.calls)
    board = assembly.board(owner)
    assert board["count"] == board["all_count"] == len(board["queue"]) == 55
    assert board["accounts"][0]["count"] == 55
    assert assembly.queue_count(owner) == 55
    assert {row["state"] for row in board["queue"]} == {"awaiting_assembly", "awaiting_dispatch"}
    assert all(len(row["items"]) == 2 and row["quantity"] == 3 for row in board["queue"])
    assert len(remote.calls) == before  # Viewing does not call marketplaces.


def test_product_verification_and_cancel_are_not_completed_orders(assembly, owner):
    view = opened(assembly, owner)
    assert assembly.board(owner)["count"] == 1
    call(assembly, owner, view, "cancel")
    assert assembly.board(owner)["assembled"] == 0
    view = opened(assembly, owner)
    complete(assembly, owner, view)
    board = assembly.board(owner)
    assert board["count"] == 1 and board["assembled"] == 0  # Mere product verification is not completion.


def test_ready_is_removed_and_counted_once_today(ready_pipeline, owner, db):
    assembly = ready_pipeline[0]
    view = all_scans(ready_pipeline, owner)
    result = call(assembly, owner, view, "complete")
    assert assembly.board(owner)["count"] == 1
    run_ready(ready_pipeline)
    run_ready(ready_pipeline)
    board = assembly.board(owner)
    assert board["assembled"] == 1 and board["count"] == 0 and not board["queue"]
    assert not sheet_rows(board["queue"])
    with db.transaction() as tx:
        row = tx.get(AssemblySession, UUID(result["session"]["id"]))
        start = datetime.combine(
            datetime.now(ZoneInfo("Europe/Moscow")).date(), time.min, ZoneInfo("Europe/Moscow")
        )
        row.finished_at = start - timedelta(seconds=1)
    assert assembly.board(owner)["assembled"] == 0
    assert assembly.board(owner)["count"] == 0  # Yesterday's completion stays excluded.
    assert assembly.completed_today(owner)["rows"] == []
    with pytest.raises(Conflict, match="больше не входит"):
        assembly.remove_today_completion(owner, row.id)


def test_completed_today_admin_reset_is_local_and_audited(ready_pipeline, owner, client, db):
    from pydantic import SecretStr

    from pack_v2.infrastructure.models import AuditEvent
    from pack_v2.modules.marking.models import MarkingAssignment
    from pack_v2.modules.orders.models import Shipment

    assembly, _, remote, account = ready_pipeline
    view = all_scans(ready_pipeline, owner)
    result = call(assembly, owner, view, "complete")
    run_ready(ready_pipeline)
    run_ready(ready_pipeline)
    session_id = result["session"]["id"]
    reset = f"/api/v2/assembly/completed/{session_id}/reset"
    second = assembly.connections.create(owner, "Second cabinet", "987654", SecretStr("synthetic-second-key"))
    identity = client.app.state.identity
    identity.create_user(owner, "operator", PASSWORD, "packer", frozenset({"pack"}))
    identity.create_user(owner, "supervisor", PASSWORD, "admin", frozenset({"pack"}))
    bind(client, assembly)
    login(client, "operator")
    assert "data-completed-open" not in client.get("/pack").text
    assert client.get("/pack/completed-today").status_code == 403
    csrf = client.get("/api/v2/me").json()["csrf"]
    assert client.post(reset, headers={"X-CSRF-Token": csrf}, json={}).status_code == 403

    client.cookies.clear()
    login(client, "supervisor")
    csrf = {"X-CSRF-Token": client.get("/api/v2/me").json()["csrf"]}
    assert "data-completed-open" in client.get("/pack").text
    scope = client.get("/pack/completed-today", params={"account_id": str(second)})
    assert scope.status_code == 200 and "Сегодня собранных заказов нет" in scope.text
    assert client.post(reset, headers=csrf, json={"account_id": str(second)}).status_code == 404
    older_id = UUID(int=0)
    with db.transaction() as tx:
        saved = tx.get(AssemblySession, UUID(session_id))
        tx.add(
            AssemblySession(
                id=older_id,
                user_id=saved.user_id,
                account_id=saved.account_id,
                order_id=saved.order_id,
                shipment_id=saved.shipment_id,
                credential_revision=saved.credential_revision,
                posting_number=saved.posting_number,
                status="ready",
                lease_token=uuid4(),
                lease_until=saved.lease_until,
                refresh_run_id=saved.refresh_run_id,
                finished_at=saved.finished_at,
            )
        )
    assert (
        client.post(f"/api/v2/assembly/completed/{older_id}/reset", headers=csrf, json={}).status_code == 409
    )
    page = client.get("/pack/completed-today", params={"account_id": str(account)})
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert view["posting_number"] in page.text and page.text.count("Снять отметку") == 1
    assert "ii50082908916" in page.text
    assert client.post(reset, json={}).status_code == 403
    before = len(remote.calls), len(remote.ship_calls)
    assert client.post(reset, headers=csrf, json={}).status_code == 204
    assert client.post(reset, headers=csrf, json={}).status_code == 204
    assert (len(remote.calls), len(remote.ship_calls)) == before
    board = client.get("/api/v2/assembly/board").json()
    assert board["assembled"] == 0 and board["count"] == 1
    with db.transaction() as tx:
        saved = tx.get(AssemblySession, UUID(session_id))
        assert saved.status == "cancelled"
        assert tx.get(Shipment, saved.shipment_id).state == "awaiting_dispatch"
        assert tx.scalar(select(MarkingAssignment)).released_at is None
        audit = tx.scalars(select(AuditEvent).where(AuditEvent.kind == "assembly_reset")).all()
        assert sorted(event.subject_id for event in audit) == [older_id, saved.id]


def test_scope_counts_and_sheet_do_not_mix_accounts(assembly, owner, db):
    connections = assembly.connections
    from pydantic import SecretStr

    second = connections.create(owner, "Second cabinet", "987654", SecretStr("synthetic-second-key"))
    execute(assembly.orders, owner, second, db)
    first = next(a.id for a in connections.account_labels(owner, section="pack") if a.id != second)
    board = assembly.board(owner, first)
    assert board["all_count"] == 2 and board["count"] == 1
    assert len(board["queue"]) == 1 and board["queue"][0]["account_id"] == str(first)
    sheet = sheet_rows(assembly.board(owner)["queue"])
    assert len(sheet) == 4  # Each cabinet's goods remain separate.
    with pytest.raises(NotFound):
        assembly.board(owner, uuid4())
    with pytest.raises(NotFound):
        assembly.refresh(owner, uuid4())


def test_page_and_sheet_follow_same_scope_and_escape_marketplace_text(assembly, owner, client, db):
    bind(client, assembly)
    login(client)
    from pack_v2.modules.orders.models import ShipmentItem

    with db.transaction() as tx:
        item = tx.scalar(select(ShipmentItem))
        item.name = "<script>window.bad = true</script>"
    response = client.get("/pack")
    assert response.status_code == 200, response.text
    assert "&lt;script&gt;" in response.text and "<script>window.bad" not in response.text
    assert "<h1>Сборка</h1>" not in response.text
    assert "Повторить проверку" not in response.text
    assert "assembly-scan-icon" not in response.text and "data-home-scanner-status" in response.text
    assert re.findall(r"<th>([^<]+)</th>", response.text) == [
        "Номер отправления",
        "Фото / Товары",
        "Кабинет / Склад",
        "Статус площадки",
    ]
    assert 'aria-label="Перейти к сборке отправления 59511155-0034-1"' in response.text
    board = client.get("/api/v2/assembly/board").json()
    assert board["count"] == 1 and board["queue"][0]["items"]
    assert board["queue"][0]["secondary_number"] == "ii50082908916"
    assert "Отгрузить до 22.11.2026 12:00 МСК" in response.text
    sheet = client.get("/pack/orders-sheet")
    assert sheet.status_code == 200 and sheet.headers["cache-control"] == "no-store"
    assert "59511155-0034-1" in sheet.text
    assert re.search(r"data-print-sheet>.*?Печать</button>", sheet.text, re.S)
    assert 'data-a4-auto="true"' not in sheet.text and "data-a4-download=" in sheet.text
    assert "document-print.js" in sheet.text and "ANEX" in sheet.text
    assert "&lt;script&gt;" in sheet.text and "<script>window.bad" not in sheet.text
    assert client.get("/api/v2/assembly/board?account_id=" + str(uuid4())).status_code == 404


def test_only_pack_permission_can_refresh_but_not_change_connections(assembly, owner, client):
    identity = client.app.state.identity
    packer = identity.create_user(owner, "packer", PASSWORD, "packer", frozenset({"pack"}))
    bind(client, assembly)
    login(client, "packer")
    page = client.get("/pack")
    csrf = re.search(r'name="csrf-token" content="([^"]+)"', page.text).group(1)
    assert client.post("/api/v2/assembly/refresh", json={}).status_code == 403
    before = len(assembly.connections.reader_factory.__self__.calls)
    response = client.post("/api/v2/assembly/refresh", json={}, headers={"x-csrf-token": csrf})
    assert response.status_code == 202 and len(response.json()["run_ids"]) == 1
    assert len(assembly.connections.reader_factory.__self__.calls) == before
    repeated = client.post("/api/v2/assembly/refresh", json={}, headers={"x-csrf-token": csrf})
    assert repeated.json()["run_ids"] == response.json()["run_ids"]
    assert client.get("/pack/orders-sheet").status_code == 200
    assert client.get("/settings").status_code in (403, 303)
    no_pack = identity.create_user(owner, "orders-only", PASSWORD, "packer", frozenset({"orders"}))
    with pytest.raises(Forbidden):
        assembly.refresh(no_pack)
    assert packer.can("pack")


def test_same_goods_aggregate_only_within_one_cabinet(assembly, owner, db):
    remote = assembly.connections.reader_factory.__self__
    remote.postings.append(
        posting(
            "90000000-0002-1",
            tracking_number="TRACK2",
            scanit="iiSYNTH2",
            barcodes={"upper_barcode": "90000000-0002-1", "lower_barcode": "TRACK2"},
            parent_posting_number=None,
            related_postings={"related_posting_numbers": []},
        )
    )
    account = assembly.connections.account_labels(owner, section="pack")[0].id
    execute(assembly.orders, owner, account, db)
    rows = sheet_rows(assembly.board(owner)["queue"])
    assert len(rows) == 2
    assert sorted(row["quantity"] for row in rows) == [2, 4]
    assert all(len(row["postings"]) == 2 for row in rows)


def test_browser_can_remove_completion_and_return_to_scanner(ready_pipeline, owner, client):
    import shutil

    from playwright.sync_api import expect, sync_playwright

    if not shutil.which("chromium"):
        pytest.skip("System Chromium required")
    assembly = ready_pipeline[0]
    view = all_scans(ready_pipeline, owner)
    assert call(assembly, owner, view, "complete")["ok"]
    run_ready(ready_pipeline)
    run_ready(ready_pipeline)
    bind(client, assembly)
    login(client)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def request(route):
            req = route.request
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("http://testserver/**", request)
        page.route("https://**", lambda route: route.abort())
        page.goto("http://testserver/pack")
        trigger = page.get_by_role("button", name="1 Собрано сегодня", exact=True)
        trigger.click()
        dialog = page.get_by_role("dialog", name="Собрано сегодня", exact=True)
        expect(dialog.get_by_text(view["posting_number"], exact=True)).to_be_visible()
        assert len(page.context.pages) == 1
        page.once("dialog", lambda confirmation: confirmation.accept())
        dialog.get_by_role("button", name="Снять отметку", exact=True).click()
        expect(dialog.get_by_role("status")).to_contain_text("Отметка снята")
        expect(dialog.get_by_text("Сегодня собранных заказов нет.")).to_be_visible()
        expect(page.locator("[data-assembled-count]")).to_have_text("0")
        expect(page.locator("[data-queue-count]")).to_have_text("1")
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(page.locator("#assembly-home-code")).to_be_focused()
        assert not errors
        browser.close()


def test_real_browser_refresh_row_scanning_and_a4_print(assembly, owner, client):
    import shutil

    from playwright.sync_api import expect, sync_playwright
    from test_assembly import MUFT, work

    if not shutil.which("chromium"):
        pytest.skip("System Chromium required")
    bind(client, assembly)
    login(client)
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        page.on("pageerror", lambda error: errors.append(str(error)))

        def request(route):
            req = route.request
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("http://testserver/**", request)
        page.route("https://**", lambda route: route.abort())
        page.goto("http://testserver/pack")
        home = page.locator("#assembly-home-code")
        expect(home).to_be_focused()
        expect(page.locator("[data-home-scanner-status]")).to_have_text("Сканер готов")
        expect(page.locator("[data-scan-form] .assembly-scanner-key")).to_have_text("Enter ↵")
        page.mouse.click(2, 500)
        expect(home).to_be_focused()
        expect(page.locator("[data-queue-count]")).to_have_text("1")
        expect(page.locator("[data-shipment-secondary]")).to_have_text("ii50082908916")
        expect(page.locator("[data-shipment-deadline]")).to_have_text("Отгрузить до 22.11.2026 12:00 МСК")
        expect(page.locator(".assembly-accounts [aria-current=page]")).to_contain_text("Все заказы")
        expect(page.get_by_role("heading", name="Сборка", exact=True)).to_have_count(0)
        refresh = page.locator("[data-orders-refresh]")
        expect(page.locator("[data-refresh-message]")).to_be_hidden()
        refresh.click()
        expect(page.get_by_role("button", name="Обновляем заказы…", exact=True)).to_be_disabled()
        message = page.locator("[data-refresh-message]")
        expect(message).to_be_visible()
        button_box, message_box = refresh.bounding_box(), message.bounding_box()
        assert message_box["y"] >= button_box["y"] + button_box["height"]
        assert abs(message_box["x"] - button_box["x"]) < 2
        page.screenshot(path="/tmp/ozon-pack-v2-refresh-progress.png", full_page=True)
        remote = assembly.connections.reader_factory.__self__
        remote.fbs_mode = "denied"
        work(assembly)
        expect(refresh).to_have_text("Обновить заказы", timeout=15000)
        expect(message).to_be_visible()
        expect(message).to_have_class(re.compile("access-error"))
        remote.fbs_mode = "ok"
        refresh.click()
        work(assembly)
        expect(refresh).to_be_enabled(timeout=15000)
        expect(refresh).to_have_text("Обновлено")
        expect(message).to_be_hidden()
        with page.expect_response(lambda response: "/api/v2/assembly/board" in response.url):
            page.locator("[data-assembly]").evaluate(
                "node => node.dispatchEvent(new Event('assembly-board-change'))"
            )
        expect(refresh).to_have_text("Обновлено")
        page.wait_for_timeout(900)
        expect(refresh).to_have_text("Обновлено")
        expect(refresh).to_have_text("Обновить заказы", timeout=2000)
        row = page.get_by_role("button", name="Открыть отправление 59511155-0034-1", exact=True)
        row.focus()
        with page.expect_response(lambda response: "/api/v2/assembly/board" in response.url):
            page.locator("[data-assembly]").evaluate(
                "node => node.dispatchEvent(new Event('assembly-board-change'))"
            )
        expect(row).to_be_focused()
        expect(page.locator("[data-queue-rows]>tr>td").nth(0)).to_contain_text("ii50082908916")
        expect(page.locator("[data-queue-rows]>tr>td").nth(1).locator(".shipment-product")).to_have_count(2)
        page.screenshot(path="/tmp/ozon-pack-v2-assembly-board-desktop.png", full_page=True)
        page.get_by_role("button", name="Перейти к сборке отправления 59511155-0034-1", exact=True).click()
        expect(page.locator("[data-assembly-message]")).to_contain_text("Получаем актуальный состав")
        work(assembly)
        expect(page.locator("[data-assembly-count]")).to_have_text("0 из 3", timeout=15000)
        expect(
            page.locator("[data-assembly-stage], [data-scanner-state], .assembly-scan-icon")
        ).to_have_count(0)
        expect(page.get_by_role("button", name="Повторить проверку", exact=True)).to_have_count(0)
        scanner = page.locator("#assembly-code")
        expect(scanner).to_be_focused()
        page.locator("[data-assembly-footer]").click()
        expect(scanner).to_be_focused()
        page.mouse.click(2, 500)
        expect(scanner).to_be_focused()
        page.keyboard.type(MUFT)
        page.keyboard.press("Enter")
        expect(page.locator("[data-assembly-count]")).to_have_text("1 из 3")
        scanner.fill("SYNTHETIC-NOT-IN-ORDER")
        scanner.press("Enter")
        expect(page.locator("[data-assembly-message]")).to_contain_text("не входит")
        expect(page.locator("[data-assembly-count]")).to_have_text("1 из 3")
        assert page.locator("[data-assembly-message]").evaluate(
            '(node) => node.getBoundingClientRect().top > document.querySelector("#assembly-code").getBoundingClientRect().bottom'
        )
        page.screenshot(path="/tmp/ozon-pack-v2-assembly-modal-desktop.png", full_page=True)
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path="/tmp/ozon-pack-v2-assembly-modal-mobile.png", full_page=True)
        page.get_by_role("button", name="Отменить сборку", exact=True).click()
        expect(page.locator("[data-assembly-modal]")).to_be_hidden()
        expect(page.locator("#assembly-home-code")).to_be_focused()
        expect(page.locator("[data-assembled-count]")).to_have_text("0")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.add_init_script("""document.addEventListener('load', event => {
            if(event.target.matches?.('iframe.printing-frame')) event.target.contentWindow.print = () => { window.__printed = (window.__printed || 0) + 1; };
        }, true);""")
        page.goto("http://testserver/pack/orders-sheet")
        expect(page.locator("[data-a4-status]")).to_be_hidden()
        page.get_by_role("button", name="Печать", exact=True).click()
        expect(page.locator("[data-a4-status]")).to_contain_text("Открыто окно печати", timeout=15000)
        expect(page.locator("tbody tr")).to_have_count(2)
        page.pdf(path="/tmp/ozon-pack-v2-assembly-orders-a4.pdf", prefer_css_page_size=True)
        assert not errors
        browser.close()


def test_board_reads_the_requested_receipt_even_after_another_refresh(assembly, owner, client):
    from test_assembly import work

    bind(client, assembly)
    login(client)
    first = assembly.refresh(owner)["run_ids"][0]
    work(assembly)
    second = assembly.refresh(owner)["run_ids"][0]
    assert first != second
    response = client.get("/api/v2/assembly/board", params={"run_id": first})
    assert response.status_code == 200
    assert [(r["id"], r["status"]) for r in response.json()["syncs"]] == [(first, "succeeded")]
    assert client.get("/api/v2/assembly/board", params={"run_id": "invalid"}).status_code == 422
    assert client.get("/api/v2/assembly/board", params=[("run_id", first)] * 101).status_code == 422


@pytest.mark.parametrize(
    "references,order_number,expected",
    [
        (
            (("label_barcode", "same"), ("tracking_number", "carrier"), ("label_barcode", "ii-second")),
            "order",
            "ii-second",
        ),
        ((("label_barcode", "MARKET-BOX"), ("layout_digest", "internal-layout")), "order", "MARKET-BOX"),
        ((("tracking_number", "AVITO-TRACK"),), "order", "AVITO-TRACK"),
        ((("posting_number", "same"), ("campaign_id", "private-campaign")), "order", "order"),
        ((("label_barcode", "same"), ("layout_digest", "internal-layout")), "same", None),
    ],
)
def test_secondary_number_uses_only_displayable_aliases(assembly, owner, references, order_number, expected):
    from dataclasses import replace

    row = assembly.orders.list_shipments(owner).items[0]
    view = replace(row, posting_number="same", references=references, order_number=order_number)
    assert view.secondary_number == expected
