"""Two return tabs keep daily acts and scoped scanner receipts consistent."""

from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest
from conftest import login
from playwright.sync_api import expect
from pydantic import SecretStr
from sqlalchemy import func, select
from test_instance_data import pipeline as pipeline
from test_operations import operations as operations
from test_operations import return_raw, sync_returns
from test_operations_browser import page as page
from test_readiness import ready_pipeline as ready_pipeline

from pack_v2.infrastructure.jobs import Queue
from pack_v2.modules.returns.models import ReturnAct, ReturnRecord
from pack_v2.modules.returns.public import ReturnBarcodeMismatch
from pack_v2.shared.errors import Conflict, NotFound


def two_records(operations, owner):
    remote = operations[2][2]
    remote.return_rows = [return_raw("100"), return_raw("101")]
    return sync_returns(operations, owner)


def test_preview_is_read_only_and_respects_moscow_day(operations, owner, db, client):
    service = operations[0]
    rows = two_records(operations, owner)
    with db.transaction() as tx:
        tx.get(ReturnRecord, UUID(rows[0]["id"])).received_at = datetime(2026, 11, 27, 21, tzinfo=UTC)
        tx.get(ReturnRecord, UUID(rows[1]["id"])).received_at = datetime(2026, 11, 28, 21, tzinfo=UTC)
    login(client)
    result = client.get("/api/v2/returns/daily-preview?day=2026-11-28")
    assert result.status_code == 200
    assert {key: result.json()[key] for key in ("count", "accounts", "acts", "day")} == {
        "count": 1,
        "accounts": 1,
        "acts": 1,
        "day": "2026-11-28",
    }
    with db.transaction() as tx:
        assert tx.scalar(select(func.count()).select_from(ReturnAct)) == 0
    made = service.create_daily(owner, uuid4(), date(2026, 11, 28))
    assert service.detail(owner, UUID(made["act_id"]))["total"] == 1
    assert service.daily_preview(owner, date(2026, 11, 28))["count"] == 0


def test_scoped_scan_does_not_accept_another_return_with_the_same_barcode(operations, owner):
    service = operations[0]
    rows = two_records(operations, owner)
    made = service.create_daily(owner, uuid4(), date(2026, 11, 28))
    act_id = UUID(made["act_id"])
    record = service.scan_return(owner, "RETURN-101")
    assert record["act_id"] == str(act_id)
    fragment = service.receipt(owner, act_id, UUID(record["id"]))
    assert len(fragment["lines"]) == 1 and fragment["record"]["external_id"] == "101"
    with pytest.raises(ReturnBarcodeMismatch):
        service.change(
            owner,
            uuid4(),
            act_id,
            fragment["act"]["revision"],
            action="scan",
            code="wrong-product",
            return_id=UUID(record["id"]),
        )
    command = uuid4()
    first = service.change(
        owner,
        command,
        act_id,
        fragment["act"]["revision"],
        action="scan",
        code="OZN634662543",
        note="Проверена упаковка",
        return_id=UUID(record["id"]),
    )
    again = service.change(
        owner,
        command,
        act_id,
        fragment["act"]["revision"],
        action="scan",
        code="OZN634662543",
        note="Проверена упаковка",
        return_id=UUID(record["id"]),
    )
    assert first == again
    quantities = {line["return_id"]: line["scanned"] for line in first["act"]["lines"]}
    assert quantities[record["id"]] == 1 and sum(quantities.values()) == 1
    assert [line["note"] for line in first["act"]["lines"] if line["scanned"]] == ["Проверена упаковка"]
    with pytest.raises(Conflict, match="уже полностью принят") as duplicate:
        service.change(
            owner,
            uuid4(),
            act_id,
            first["act"]["revision"],
            action="scan",
            code="OZN634662543",
            return_id=UUID(record["id"]),
        )
    assert not isinstance(duplicate.value, ReturnBarcodeMismatch)
    with pytest.raises(Conflict):
        service.change(
            owner,
            command,
            act_id,
            fragment["act"]["revision"],
            action="scan",
            code="OZN634662543",
            return_id=UUID(next(r["id"] for r in rows if r["id"] != record["id"])),
        )
    with pytest.raises(NotFound):
        service.receipt(owner, act_id, uuid4())


@pytest.mark.parametrize("code", ["RETURN-100", "ii50082908916", "59511155-0034-1", "00054321"])
def test_both_return_and_shipment_stickers_open_receipt_without_accepting_the_product(
    operations, owner, code
):
    service = operations[0]
    sync_returns(operations, owner)
    made = service.create_daily(owner, uuid4(), date(2026, 11, 28))
    record = service.scan_return(owner, code)
    assert record["external_id"] == "100" and record["act_id"] == made["act_id"]
    before = service.detail(owner, UUID(made["act_id"]))
    assert before["lines"][0]["decision"] == "" and before["lines"][0]["scanned"] == 0


def test_pickup_lists_are_grouped_and_account_filter_is_preserved(operations, owner, db, page):
    service, _, flow = operations
    sync_returns(operations, owner)
    other = flow[0].connections.create(owner, "Другой кабинет", "123125", SecretStr("synthetic-other-key"))
    service.request_sync(owner, other)
    service.perform(Queue(db).claim(120))
    preview = service.daily_preview(owner, date(2026, 11, 28))
    assert (preview["count"], preview["accounts"], preview["acts"]) == (2, 2, 2)
    with pytest.raises(Conflict):
        service.scan_return(owner, "ii50082908916", other)
    with db.transaction() as tx:
        for row in tx.scalars(select(ReturnRecord)):
            row.state = "pickup"
            row.status_label = "В пункте выдачи"
    browser, _ = page
    browser.goto("http://testserver/returns")
    expect(browser.get_by_role("navigation", name="Разделы возвратов").get_by_role("link")).to_have_count(2)
    expect(browser.locator("[data-return-group]")).to_have_count(2)
    expect(browser.locator(".returns-table th").nth(2)).to_have_text("Кабинет / Пункт выдачи / Склад")
    expect(browser.locator("[data-shipment-secondary]")).to_have_text("ii50082908916")
    expect(browser.locator("[data-return-barcode]")).to_have_count(2)
    expect(browser.locator("[data-return-sticker]")).to_have_count(0)
    expect(browser.get_by_role("link", name="Все возвраты", exact=True)).to_have_count(0)
    browser.get_by_role("navigation", name="Кабинеты возвратов").get_by_role("link").filter(
        has_text="Другой кабинет"
    ).click()
    expect(browser.locator("[data-return-group]")).to_have_count(1)
    expect(browser.locator("[data-return-group]")).to_have_attribute("data-return-group", str(other))
    expect(browser.locator("[data-shipment-secondary]")).to_have_count(0)
    expect(browser.locator("[data-return-barcode]")).to_have_text("RETURN-100")
    expect(browser.get_by_role("link", name="Лист для поездки А4", exact=True)).to_have_attribute(
        "href", f"/returns/trip/print?account_id={other}"
    )


@pytest.mark.parametrize("width", [1440, 390])
def test_daily_act_and_two_stage_scanner_keep_focus_and_scope(operations, owner, db, page, width):
    service = operations[0]
    two_records(operations, owner)
    browser, _ = page
    browser.set_viewport_size({"width": width, "height": 900})
    browser.goto("http://testserver/returns?tab=acceptance")
    scanner = browser.locator("#return-sticker")
    expect(scanner).to_be_focused()
    browser.get_by_role("heading", name="Возвраты", exact=True).click()
    expect(scanner).to_be_focused()
    browser.get_by_label("Дата получения", exact=True).fill("2026-11-28")
    expect(browser.locator("[data-return-preview]")).to_contain_text("Возвратов: 2")
    browser.get_by_role("button", name="Составить акт", exact=True).click()
    expect(browser.locator("[data-act-card]")).to_have_count(1)
    scanner.fill("RETURN-101")
    scanner.press("Enter")
    dialog = browser.locator("[data-return-dialog]")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("columnheader", name="Отметка")).to_have_count(0)
    expect(dialog.get_by_role("button", name="Принят", exact=True)).to_have_count(0)
    rejection = dialog.get_by_role("button", name="Не принят", exact=True)
    expect(rejection).to_have_count(0)
    product = dialog.locator("[data-return-scan] input")
    expect(product).to_be_focused()
    for sticker in ("RETURN-100", "ii99999999999"):
        product.fill(sticker)
        product.press("Enter")
        expect(dialog.locator("[data-return-message].error")).to_have_text(
            "Отсканирован стикер. Отсканируйте штрихкод товара."
        )
        expect(rejection).to_have_count(0)
        expect(product).to_be_focused()
    product.fill("wrong-product")
    product.press("Enter")
    expect(dialog.locator("[data-return-message]")).to_have_text("Товар не соответствует возврату.")
    expect(rejection).to_be_visible()
    expect(product).to_be_focused()
    dialog.get_by_label("Комментарий к товару").fill("Упаковка цела")
    product.fill("OZN634662543")
    product.press("Enter")
    expect(dialog.locator("[data-return-message]")).to_have_text("Возврат принят")
    expect(rejection).to_have_count(0)
    expect(browser.locator("[data-act-progress]")).to_have_text("Отмечено 1 из 2")
    browser.screenshot(path=f"/tmp/pack-v2-return-receipt-{width}.png", full_page=False)
    expect(dialog).not_to_be_visible()
    expect(scanner).to_be_focused()
    assert browser.evaluate("document.documentElement.scrollWidth <= innerWidth")
    acts = service.acts(owner)
    assert len(acts) == 1 and acts[0]["marked"] == 1
    accepted = [line for line in service.detail(owner, UUID(acts[0]["id"]))["lines"] if line["decision"]]
    assert [line["note"] for line in accepted] == ["Упаковка цела"]
    browser.screenshot(path=f"/tmp/pack-v2-return-acceptance-{width}.png", full_page=True)


def test_sticker_without_act_does_not_create_an_act_and_keeps_scanner_active(operations, owner, db, page):
    sync_returns(operations, owner)
    browser, _ = page
    browser.goto("http://testserver/returns?tab=acceptance")
    scanner = browser.locator("#return-sticker")
    scanner.fill("RETURN-100")
    scanner.press("Enter")
    expect(browser.locator("[data-returns-message]")).to_contain_text("ещё не составлен акт")
    expect(scanner).to_be_focused()
    with db.transaction() as tx:
        assert tx.scalar(select(func.count()).select_from(ReturnAct)) == 0


@pytest.mark.parametrize("sticker", ["RETURN-100", "ii50082908916"])
def test_sticker_then_product_automatically_marks_return_accepted(operations, owner, page, sticker):
    service = operations[0]
    sync_returns(operations, owner)
    made = service.create_daily(owner, uuid4(), date(2026, 11, 28))
    browser, _ = page
    browser.goto("http://testserver/returns?tab=acceptance")
    browser.locator("#return-sticker").fill(sticker)
    browser.locator("#return-sticker").press("Enter")
    dialog = browser.locator("[data-return-dialog]")
    expect(dialog).to_be_visible()
    assert service.detail(owner, UUID(made["act_id"]))["lines"][0]["decision"] == ""
    dialog.locator("[data-return-scan] input").fill("OZN634662543")
    dialog.locator("[data-return-scan] input").press("Enter")
    expect(dialog.locator("[data-return-message]")).to_have_text("Возврат принят")
    assert service.detail(owner, UUID(made["act_id"]))["lines"][0]["decision"] == "accepted"


@pytest.mark.parametrize("inside_act", [False, True])
@pytest.mark.parametrize("accepted_before", [False, True])
def test_rejection_in_receipt_requires_barcode_mismatch_and_comment(
    operations, owner, page, accepted_before, inside_act
):
    service = operations[0]
    record = sync_returns(operations, owner)[0]
    made = service.create_daily(owner, uuid4(), date(2026, 11, 28))
    act_id = UUID(made["act_id"])
    if accepted_before:
        act = service.detail(owner, act_id)
        service.change(
            owner,
            uuid4(),
            act_id,
            act["revision"],
            action="scan",
            code="OZN634662543",
            return_id=UUID(record["id"]),
        )
    browser, _ = page
    browser.emulate_media(reduced_motion="reduce" if accepted_before else "no-preference")
    browser.goto(
        f"http://testserver/returns/acts/{act_id}"
        if inside_act
        else "http://testserver/returns?tab=acceptance"
    )
    scanner = browser.locator("#return-scan" if inside_act else "#return-sticker")
    scanner.fill("RETURN-100")
    scanner.press("Enter")
    dialog = browser.locator("[data-return-dialog]")
    expect(dialog).to_be_visible()
    rejection = dialog.get_by_role("button", name="Не принят", exact=True)
    expect(rejection).to_have_count(0)
    product = dialog.locator("[data-return-scan] input")
    notice = dialog.locator("[data-return-message]")
    notice.evaluate("""node => {
        const animate = node.animate.bind(node);
        node.dataset.animationCount = '0';
        node.animate = (...args) => {
            node.dataset.animationCount = String(Number(node.dataset.animationCount) + 1);
            return animate(...args);
        };
    }""")
    if accepted_before:
        expect(dialog.locator("[data-receipt-quantity]")).to_have_text("1 / 1")
        product.fill("OZN634662543")
        product.press("Enter")
        expect(notice).to_have_text("Товар уже полностью принят")
        expect(rejection).to_have_count(0)
    product.fill("wrong-product")
    product.press("Enter")
    expect(notice).to_have_text("Товар не соответствует возврату.")
    expect(notice).to_have_attribute("data-animation-count", "0" if accepted_before else "1")
    comment = dialog.get_by_label("Комментарий к товару")
    expect(comment).to_be_visible()
    table = dialog.locator("table").bounding_box()
    assert comment.bounding_box()["y"] >= table["y"] + table["height"]
    rejection.click()
    expect(notice).to_contain_text("Укажите причину")
    expect(comment).to_be_focused()
    assert service.detail(owner, act_id)["lines"][0]["decision"] == ("accepted" if accepted_before else "")
    comment.fill("В упаковке другой товар")
    rejection.click()
    expect(dialog.locator("[data-return-message]")).to_have_text("Товар не принят")
    expect(browser.locator("[data-act-progress]")).to_have_text("Отмечено 1 из 1")
    line = service.detail(owner, act_id)["lines"][0]
    assert line["decision"] == "rejected" and line["scanned"] == 0
    assert line["note"] == "В упаковке другой товар"
    browser.goto("http://testserver/logs")
    expect(
        browser.locator(".journal-success").filter(has_text="Сохранена отметка «Не принят»")
    ).to_be_visible()
    expect(
        browser.locator(".journal-failure").filter(has_text="Товар не соответствует возврату.")
    ).to_be_visible()


def test_daily_act_lost_ack_recovers_the_original_command(operations, owner, client, db, page):
    sync_returns(operations, owner)
    browser, _ = page
    browser.goto("http://testserver/returns?tab=acceptance")
    browser.get_by_label("Дата получения", exact=True).fill("2026-11-28")
    dropped = False

    def lose_ack(route):
        nonlocal dropped
        req = route.request
        response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
        if not dropped:
            dropped = True
            route.abort()
        else:
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

    browser.route("http://testserver/api/v2/returns/daily-acts", lose_ack)
    browser.get_by_role("button", name="Составить акт", exact=True).click()
    expect(browser.get_by_role("button", name="Проверить создание акта", exact=True)).to_be_enabled()
    browser.get_by_role("button", name="Проверить создание акта", exact=True).click()
    expect(browser.locator("[data-act-card]")).to_have_count(1)
    with db.transaction() as tx:
        assert tx.scalar(select(func.count()).select_from(ReturnAct)) == 1


def test_unknown_received_return_can_still_be_explicitly_confirmed(operations, owner, db, page):
    row = sync_returns(operations, owner)[0]
    with db.transaction() as tx:
        saved = tx.get(ReturnRecord, UUID(row["id"]))
        saved.state, saved.received_at = "unknown", None
    browser, _ = page
    browser.goto("http://testserver/returns?tab=acceptance")
    browser.locator("summary").filter(has_text="Требуют подтверждения получения").click()
    browser.get_by_role("button", name="Подтвердить получение", exact=True).click()
    expect(browser.locator("[data-return-preview]")).to_contain_text("Возвратов: 1")
    expect(browser.get_by_role("button", name="Составить акт", exact=True)).to_be_enabled()
    with db.transaction() as tx:
        assert tx.get(ReturnRecord, UUID(row["id"])).state == "received"
        assert tx.scalar(select(func.count()).select_from(ReturnAct)) == 0


def test_act_autosaves_drafts_in_order_and_copies_only_posting(operations, owner, page):
    service = operations[0]
    two_records(operations, owner)
    act_id = UUID(service.create_daily(owner, uuid4(), date(2026, 11, 28))["act_id"])
    revision = service.detail(owner, act_id)["revision"]
    browser, _ = page
    browser.goto(f"http://testserver/returns/acts/{act_id}")
    act = browser.locator("[data-return-act]")
    rows = act.locator("[data-return-line]")
    expect(act.locator(".return-act-lines th").nth(2)).to_have_text("Склад")
    expect(rows.first.locator(".act-warehouse")).to_have_count(1)
    expect(act.locator("[data-return-save]")).to_have_count(0)
    expect(rows.first.locator("[data-shipment-secondary]")).to_have_text("ii50082908916")
    assert {node.strip() for node in rows.locator("[data-return-barcode]").all_text_contents()} == {
        "RETURN-100",
        "RETURN-101",
    }
    browser.evaluate("""() => {
      Object.defineProperty(navigator,'clipboard',{value:{writeText:async value=>{window.copied=value}}});
      const fetch = window.fetch;
      window.calls=[];
      window.fetch = async (url,opts) => {
        if (!url.startsWith('/api/v2/returns/acts/') || opts?.method!=='POST') return fetch(url,opts);
        window.calls.push(JSON.parse(opts.body));
        document.documentElement.dataset.autosaves=window.calls.length;
        if (window.calls.length===1) await new Promise(resolve=>window.resumeWrite=resolve);
        return fetch(url,opts);
      };
    }""")
    rows.first.locator("[data-copy-posting]").click()
    assert browser.evaluate("window.copied") == "59511155-0034-1"
    note = rows.first.locator("[data-return-note]")
    decision = rows.first.locator("[data-return-decision]")
    confirm = act.locator("[data-return-confirm]")
    note.fill("Сначала текст")
    expect(browser.locator("html")).to_have_attribute("data-autosaves", "1")
    note.fill("Последний текст")
    decision.select_option("accepted")
    rows.last.locator("[data-return-decision]").select_option("rejected")
    expect(rows.last.locator("[data-line-error]")).to_be_visible()
    expect(confirm).to_be_disabled()
    other_note = rows.last.locator("[data-return-note]")
    other_note.fill("Другой товар")
    browser.evaluate("window.resumeWrite()")
    expect(act.locator("[data-act-progress]")).to_have_text("Отмечено 2 из 2")
    expect(confirm).to_be_enabled()
    expect(other_note).to_be_focused()
    assert browser.evaluate("window.calls.map(item=>item.revision)") == list(range(revision, revision + 3))
    assert "Другой товар" not in browser.evaluate("JSON.stringify(sessionStorage)")
    browser.reload()
    expect(note).to_have_value("Последний текст")
    expect(decision).to_have_value("accepted")
    expect(other_note).to_have_value("Другой товар")
    expect(rows.last.locator("[data-return-decision]")).to_have_value("rejected")
    positions = browser.locator(".return-act-footer .btn, [data-act-progress]").evaluate_all(
        "nodes => nodes.map(el=>{const box=el.getBoundingClientRect();return box.y+box.height/2})"
    )
    assert len(positions) == 3 and max(positions) - min(positions) <= 1
    browser.set_viewport_size({"width": 390, "height": 844})
    assert browser.evaluate("document.documentElement.scrollWidth <= innerWidth")
    browser.screenshot(path="/tmp/pack-rc91-mobile.png", full_page=True)
    other_note.fill("Причина уточнена")
    confirm.click()
    expect(act).to_have_attribute("data-readonly", "true")
    expect(rows.last).to_contain_text("Причина уточнена")
    expect(act.locator("[data-return-note]")).to_have_count(0)


def test_partial_scan_kept_after_autosave_and_manual_reset(operations, owner, page):
    raw = return_raw()
    raw["product"]["quantity"] = 2
    operations[2][2].return_rows = [raw]
    sync_returns(operations, owner)
    service = operations[0]
    act_id = UUID(service.create_daily(owner, uuid4(), date(2026, 11, 28))["act_id"])
    browser, _ = page
    browser.goto(f"http://testserver/returns/acts/{act_id}")
    scanner = browser.locator("#return-scan")
    scanner.fill("RETURN-100")
    scanner.press("Enter")
    scanner = browser.locator("#return-receipt-scan")
    scanner.fill("OZN634662543")
    scanner.press("Enter")
    expect(browser.locator("[data-line-scanned]")).to_have_text("1")
    browser.locator("[data-return-dialog-close]").click()
    note = browser.locator("[data-return-note]")
    note.fill("Проверка количества")
    browser.get_by_role("link", name="К списку").click()
    expect(browser.locator("[data-returns-list]")).to_be_visible()
    line = service.detail(owner, act_id)["lines"][0]
    assert (line["note"], line["scanned"], line["decision"]) == ("Проверка количества", 1, "")
    browser.goto(f"http://testserver/returns/acts/{act_id}")
    decision = browser.locator("[data-return-decision]")
    decision.select_option("accepted")
    expect(browser.locator("[data-line-scanned]")).to_have_text("2")
    decision.select_option("")
    expect(browser.locator("[data-line-scanned]")).to_have_text("0")
    expect(browser.locator("[data-return-confirm]")).to_be_disabled()
    expect(note).to_have_value("Проверка количества")


def test_act_recovers_lost_autosave_response_before_new_edits(operations, owner, client, page):
    sync_returns(operations, owner)
    service = operations[0]
    act_id = UUID(service.create_daily(owner, uuid4(), date(2026, 11, 28))["act_id"])
    browser, _ = page
    browser.goto(f"http://testserver/returns/acts/{act_id}")
    requests = []

    def drop_first(route):
        req = route.request
        requests.append(req.post_data_json["revision"])
        response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
        if len(requests) == 1:
            route.abort("failed")
        else:
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

    browser.route("http://testserver/api/v2/returns/acts/*", drop_first)
    decision = browser.locator("[data-return-decision]")
    note = browser.locator("[data-return-note]")
    decision.select_option("accepted")
    expect(browser.locator("[data-return-message]")).to_contain_text("Не удалось подтвердить сохранение")
    note.fill("После разрыва связи")
    expect(browser.locator("[data-return-confirm]")).to_be_disabled()
    browser.get_by_role("button", name="Проверить сохранение").click()
    expect(browser.locator("[data-return-act]")).to_have_attribute("data-revision", str(requests[0] + 2))
    assert requests == [requests[0], requests[0] + 1]
    browser.reload()
    expect(decision).to_have_value("accepted")
    expect(note).to_have_value("После разрыва связи")


def test_open_act_scans_are_limited_to_that_act(operations, owner):
    service = operations[0]
    rows = two_records(operations, owner)
    first, other = [
        UUID(
            service.create_act(owner, uuid4(), operations[2][3], date(2026, 11, 28), [UUID(row["id"])])[
                "act_id"
            ]
        )
        for row in rows
    ]
    code = "RETURN-" + rows[0]["external_id"]
    assert service.scan_return(owner, code, act_id=first)["id"] == rows[0]["id"]
    with pytest.raises(Conflict, match="из этого акта"):
        service.scan_return(owner, code, act_id=other)
    assert service.detail(owner, other)["marked"] == 0
