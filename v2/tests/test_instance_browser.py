"""Actual assembly controls against isolated PostgreSQL and contract-shaped Ozon."""

import re
import shutil
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from conftest import capture_browser_print, login
from playwright.sync_api import expect, sync_playwright
from test_assembly import call
from test_documents import label_job
from test_documents import labels as labels
from test_instance_data import KONVERT, MUFT, finish_data, input_data, job, open_window, state
from test_instance_data import pipeline as pipeline
from test_instance_parity import gtd_only
from test_readiness import ready_pipeline as ready_pipeline
from test_readiness import run_ready

from pack_v2.cli import worker
from pack_v2.infrastructure.jobs import Queue


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
def test_decimal_ozon_weight_can_be_submitted_through_the_assembly_form(pipeline, owner, client):
    assembly, _, remote, _ = pipeline
    product = next(
        p
        for p in remote.contexts[remote.postings[0]["posting_number"]]["products"]
        if p["product_id"] == 634662543
    )
    product.update(is_weight_needed=True, weight_min=1000.5, weight_max=2000.5)
    view = input_data(pipeline, owner)
    client.app.state.assembly = assembly
    client.app.state.connections = assembly.connections
    login(client)
    sent = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1360, "height": 960})

        def request(route):
            req = route.request
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            if req.method == "POST" and req.url.endswith("/extra"):
                sent.append(response.status_code)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("http://testserver/**", request)
        page.route("https://**", lambda route: route.abort())
        page.goto("http://testserver/pack")
        weight = page.get_by_role("spinbutton", name="Вес, г", exact=True)
        weight.fill("1500.25")
        # Force the same background refresh that can arrive during manual entry.
        weight.evaluate("""node => {
            node.dataset.beforeRefresh = "yes";
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        page.locator("[data-before-refresh]").wait_for(state="detached")
        expect(weight).to_have_value("1500.25")
        expect(weight).to_be_focused()
        assert weight.evaluate("node => node.validity.valid")
        weight.press("Enter")
        expect(page.locator("[data-assembly-message]")).to_have_text(
            "Проверяем данные экземпляров на площадке"
        )
        assert sent == [200]
        view = finish_data(pipeline, owner, view)
        assert view["data"]["can_verify"]
        browser.close()


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
@pytest.mark.parametrize("failure", ["posting_denied", "exemplars_denied", "field_format", "rate_limited"])
def test_opening_comment_identifies_stage_without_generic_rescan_suffix(pipeline, owner, client, failure):
    assembly, _, remote, _ = pipeline
    opened = assembly.open(owner, uuid4(), code=MUFT)["session"]
    if failure in ("posting_denied", "rate_limited"):
        remote.fbs_mode = "denied" if failure == "posting_denied" else "rate"
    observation = assembly.orders.perform(Queue(assembly.db).claim())
    if failure in ("exemplars_denied", "field_format"):
        if failure == "exemplars_denied":
            remote.instance_mode = "denied"
        else:
            remote.contexts[opened["posting_number"]]["products"][0]["is_gtd_needed"] = "false"
        assembly.continue_opening(observation)
    if failure != "rate_limited":
        call(assembly, owner, opened, "activate")
    current = assembly.session(owner, UUID(opened["id"]))
    expected = current["refresh_message"] if failure == "rate_limited" else current["message"]
    client.app.state.assembly = assembly
    client.app.state.connections = assembly.connections
    login(client)
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1360, "height": 960})
        page.on("pageerror", lambda error: errors.append(str(error)))

        def request(route):
            req = route.request
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("http://testserver/**", request)
        page.route("https://**", lambda route: route.abort())
        page.goto("http://testserver/pack")
        message = page.locator("[data-assembly-message]")
        expect(message).to_have_text(expected)
        expect(page.locator("[data-assembly-count]")).to_have_text("0 из 3")
        assert message.evaluate(
            "node => node.getBoundingClientRect().top > document.querySelector('#assembly-code').getBoundingClientRect().bottom"
        )
        assert "Повторите скан, чтобы запросить проверку заново" not in message.inner_text()
        if failure == "rate_limited":
            expect(message).to_have_class(re.compile("is-loading"))
            assert "429" in expected
        elif failure == "field_format":
            assert "Нужна ГТД" in expected
        assert not errors
        browser.close()


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
def test_opening_resets_idle_poll_and_activates_without_five_second_wait(pipeline, owner, identity, client):
    assembly, _, remote, _ = pipeline
    client.app.state.assembly = assembly
    client.app.state.connections = assembly.connections
    login(client)
    errors, reads = [], []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1360, "height": 960})
        page.on("pageerror", lambda error: errors.append(str(error)))
        started = datetime(2026, 12, 7, 12, tzinfo=UTC)
        page.clock.install(time=started)
        page.clock.pause_at(started + timedelta(seconds=1))

        def request(route):
            req = route.request
            if req.method == "GET" and "/api/v2/assembly/" in req.url and not req.url.endswith("/current"):
                reads.append(req.url)
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("http://testserver/**", request)
        page.route("https://**", lambda route: route.abort())
        page.goto("http://testserver/pack")
        page.clock.run_for(1)  # The idle scanner has now scheduled a five-second poll.
        scanner = page.locator("#assembly-home-code")
        scanner.fill(MUFT)
        scanner.press("Enter")
        expect(page.locator("[data-assembly-modal]")).to_be_visible()
        worker(assembly.db, identity, once=True, orders=assembly.orders, orders_minutes=0, assembly=assembly)
        page.clock.run_for(600)
        expect(page.locator("[data-assembly-count]")).to_have_text("1 из 3")
        expect(page.locator("#assembly-code")).to_be_editable()
        expect(page.locator("#assembly-code")).to_be_focused()
        assert reads and len(reads) < 8
        assert [path for path, _, _ in remote.instance_calls] == [
            "/v6/fbs/posting/product/exemplar/create-or-get"
        ]
        assert not errors
        browser.close()


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
@pytest.mark.parametrize("failure", ["empty_mark", "mark_format", "denied"])
@pytest.mark.parametrize("width", [1360, 390])
def test_background_opening_error_restores_scan_focus_and_allows_keyboard_retry(
    pipeline, owner, identity, client, failure, width
):
    assembly, _, remote, _ = pipeline
    number = remote.postings[0]["posting_number"]
    if failure == "denied":
        remote.instance_mode = "denied"
    else:
        remote.contexts[number]["products"][0]["exemplars"][0]["marks"] = [
            {"mark_type": "mandatory_mark", "mark": "" if failure == "empty_mark" else 123}
        ]
    client.app.state.assembly = assembly
    client.app.state.connections = assembly.connections
    login(client)
    posted, errors = [], []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": width, "height": 960})
        page.on("pageerror", lambda error: errors.append(str(error)))
        started = datetime(2026, 12, 8, 12, tzinfo=UTC)
        page.clock.install(time=started)
        page.clock.pause_at(started + timedelta(seconds=1))

        def request(route):
            req = route.request
            if req.method == "POST" and "/api/v2/assembly/" in req.url:
                posted.append(req.url.rsplit("/", 1)[-1])
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("http://testserver/**", request)
        page.route("https://**", lambda route: route.abort())
        page.goto("http://testserver/pack")
        page.keyboard.type(MUFT)
        page.keyboard.press("Enter")
        expect(page.locator("[data-assembly-modal]")).to_be_visible()
        worker(assembly.db, identity, once=True, orders=assembly.orders, orders_minutes=0, assembly=assembly)
        page.clock.run_for(600)
        scanner = page.locator("#assembly-code")
        message = page.locator("[data-assembly-message]")
        expect(message).to_contain_text("403" if failure == "denied" else "код маркировки")
        expect(scanner).to_be_editable()
        expect(scanner).to_be_focused()
        expect(page.locator("[data-assembly-count]")).to_have_text("0 из 3")
        if width == 390 and failure == "mark_format":
            page.screenshot(path="/tmp/pack-v2-blocked-scanner.png", full_page=True)

        remote.instance_mode = "ok"
        remote.contexts[number]["products"][0]["exemplars"][0]["marks"] = []
        page.keyboard.type(MUFT)  # No locator.fill()/click() to hide a missing scanner focus.
        page.keyboard.press("Enter")
        expect(scanner).not_to_be_editable()
        assert posted.count("retry") == 1
        expect(page.locator("[data-assembly-count]")).to_have_text("0 из 3")
        # A scheduled identity cleanup may precede the new point refresh.
        for _ in range(2):
            worker(
                assembly.db, identity, once=True, orders=assembly.orders, orders_minutes=0, assembly=assembly
            )
        page.clock.run_for(600)
        expect(scanner).to_be_editable()
        expect(scanner).to_be_focused()
        expect(page.locator("[data-assembly-count]")).to_have_text("1 из 3")
        page.keyboard.type("unknown-product-code")
        page.keyboard.press("Enter")
        expect(message).to_have_class(re.compile("error"))
        expect(scanner).to_be_focused()
        expect(page.locator("[data-assembly-count]")).to_have_text("1 из 3")
        assert not errors
        browser.close()


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
def test_late_poll_cannot_restore_cancelled_assembly_over_new_opening(pipeline, owner, client):
    assembly = pipeline[0]
    previous = open_window(pipeline, owner, code=MUFT)
    client.app.state.assembly = assembly
    client.app.state.connections = assembly.connections
    login(client)
    held, held_heartbeat, reads, errors = [], [], [], []
    old_url = f"http://testserver/api/v2/assembly/{previous['id']}"
    hold = True
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1360, "height": 960})
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.add_init_script("""(() => {
            const interval = window.setInterval.bind(window);
            window.setInterval = (callback, delay, ...args) => {
                if (delay === 20000) window.__assemblyHeartbeat = callback;
                return interval(callback, delay, ...args);
            };
        })();""")

        def request(route):
            req = route.request
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            if req.method == "POST" and req.url.endswith("/heartbeat") and hold:
                held_heartbeat.append((route, response))
                page.evaluate("console.info('assembly-test-held-heartbeat')")
                return
            if req.method == "GET" and req.url == old_url and hold:
                held.append((route, response))
                page.evaluate("console.info('assembly-test-held-read')")
                return
            if req.method == "GET" and "/api/v2/assembly/" in req.url:
                reads.append(req.url)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("http://testserver/**", request)
        page.route("https://**", lambda route: route.abort())
        with page.expect_console_message(lambda message: message.text == "assembly-test-held-read"):
            page.goto("http://testserver/pack")
        assert held
        with page.expect_console_message(lambda message: message.text == "assembly-test-held-heartbeat"):
            page.evaluate("() => { window.__heartbeatDone = window.__assemblyHeartbeat(); }")
        page.locator("[data-assembly-action=cancel]").click()
        expect(page.locator("[data-assembly-modal]")).to_be_hidden()
        expect(page.locator("[data-assembly-backdrop]")).to_be_hidden()
        scanner = page.locator("#assembly-home-code")
        expect(scanner).to_be_focused()
        assert assembly.current(owner) is None
        route, response = held_heartbeat.pop()
        route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)
        page.evaluate("() => window.__heartbeatDone")
        expect(page.locator("[data-assembly-modal]")).to_be_hidden()
        expect(scanner).to_be_focused()
        scanner.fill("ii50082908916")
        scanner.press("Enter")
        expect(page.locator("[data-assembly-count]")).to_have_text("0 из 3")
        current = assembly.current(owner)
        assert current["id"] != previous["id"] and current["status"] == "opening"
        hold = False
        with page.expect_request(f"http://testserver/api/v2/assembly/{current['id']}"):
            route, response = held.pop()
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)
        expect(page.locator("[data-assembly-count]")).to_have_text("0 из 3")
        expect(page.locator("#assembly-code")).not_to_be_editable()
        assert not errors
        browser.close()


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
@pytest.mark.parametrize("failure", ["revision_conflict", "lost_response"])
def test_cancel_closes_only_after_confirmation_and_retry_is_safe(pipeline, owner, client, db, failure):
    from pack_v2.modules.assembly.models import AssemblySession

    assembly = pipeline[0]
    previous = open_window(pipeline, owner, code=MUFT)
    client.app.state.assembly = assembly
    client.app.state.connections = assembly.connections
    login(client)
    first = True
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1360, "height": 960})

        def request(route):
            nonlocal first
            req = route.request
            is_cancel = req.method == "POST" and req.url.endswith("/cancel")
            failed = is_cancel and first
            if failed:
                first = False
                if failure == "revision_conflict":
                    with db.transaction() as tx:
                        tx.get(AssemblySession, UUID(previous["id"])).revision += 1
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            if failed and failure == "lost_response":
                route.abort("failed")
            else:
                route.fulfill(
                    status=response.status_code, headers=dict(response.headers), body=response.content
                )

        page.route("http://testserver/**", request)
        page.route("https://**", lambda route: route.abort())
        page.goto("http://testserver/pack")
        page.get_by_role("button", name="Отменить сборку", exact=True).click()
        expect(page.locator("[data-assembly-modal]")).to_be_visible()
        if failure == "lost_response":
            expect(page.locator("[data-assembly-message]")).to_contain_text("Связь прервана")
            page.locator("[data-network-retry]:visible").click()
        else:
            expect(page.locator("[data-assembly-message]")).to_contain_text("устарело")
            assert assembly.current(owner) is not None
            page.get_by_role("button", name="Отменить сборку", exact=True).click()
        expect(page.locator("[data-assembly-modal]")).to_be_hidden()
        expect(page.locator("#assembly-home-code")).to_be_focused()
        assert assembly.current(owner) is None
        assert page.evaluate("sessionStorage.length") == 0
        browser.close()


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
def test_pending_discovery_polls_at_bounded_rate_and_never_counts_initial_scan(pipeline, owner, client):
    assembly = pipeline[0]
    client.app.state.assembly = assembly
    client.app.state.connections = assembly.connections
    login(client)
    requests, errors, pending_at = [], [], []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1360, "height": 960})
        page.on("pageerror", lambda error: errors.append(str(error)))

        def request(route):
            req = route.request
            if "/api/v2/assembly/" in req.url:
                requests.append((req.method, req.url))
            if (
                req.method == "GET"
                and "/api/v2/assembly/" in req.url
                and any(method == "POST" and url.endswith("/activate") for method, url in requests)
            ):
                pending_at.append(time.monotonic())
                if len(pending_at) == 4:
                    page.evaluate("console.info('assembly-test-activation-pending')")
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("http://testserver/**", request)
        page.route("https://**", lambda route: route.abort())
        page.goto("http://testserver/pack")
        scanner = page.locator("#assembly-home-code")
        scanner.fill(MUFT)
        scanner.press("Enter")
        expect(page.locator("[data-assembly-modal]")).to_be_visible()
        # Simulate restart/another worker: the point refresh finishes, but discovery
        # is still pending in the durable queue rather than continued in memory.
        with page.expect_console_message(lambda message: message.text == "assembly-test-activation-pending"):
            assembly.orders.perform(Queue(assembly.db).claim(lease_seconds=120))
        assert pending_at[-1] - pending_at[0] >= 1.2
        expect(page.locator("[data-assembly-count]")).to_have_text("0 из 3")
        expect(page.locator("#assembly-code")).not_to_be_editable()
        assert 2 <= len(requests) <= 16
        assert sum(method == "POST" and url.endswith("/activate") for method, url in requests) == 1
        job(pipeline)
        expect(page.locator("[data-assembly-count]")).to_have_text("1 из 3")
        assert not errors
        browser.close()


@pytest.mark.skipif(not shutil.which("chromium"), reason="System Chromium required")
def test_omission_checkbox_and_final_label_scan_keep_working(ready_pipeline, labels, owner, client):
    assembly, _, remote, _ = ready_pipeline
    gtd_only(remote)
    view = open_window(ready_pipeline, owner, code=MUFT)
    client.app.state.assembly = assembly
    client.app.state.connections = assembly.connections
    client.app.state.documents = assembly.documents
    login(client)
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"), args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1360, "height": 960})
        capture_browser_print(page)
        page.on("pageerror", lambda error: errors.append(str(error)))

        def request(route):
            req = route.request
            response = client.request(req.method, req.url, headers=req.headers, content=req.post_data_buffer)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

        page.route("http://testserver/**", request)
        page.route("https://**", lambda route: route.abort())
        page.goto("http://testserver/pack")
        checkbox = page.get_by_role("checkbox", name="Не указывать", exact=True)
        field = page.locator("[data-gtd-unit]")
        field.focus()
        expect(field).to_be_focused()
        page.keyboard.type("10702020/")
        expect(field).to_have_value("10702020/")
        expect(field).to_be_focused()
        field.fill("")
        checkbox.check()
        expect(checkbox).to_be_checked()
        expect(field).to_be_disabled()
        assert not errors
        page.wait_for_function("!document.querySelector('[data-network-retry]:not([hidden])')")
        expect(page.locator("[data-assembly-message]")).to_have_text(
            "Проверяем данные экземпляров на площадке"
        )
        view = finish_data(ready_pipeline, owner, view)
        expect(page.locator(".assembly-gtd .access-ok")).to_have_text("ГТД принята Ozon", timeout=12000)
        checkbox.uncheck()
        expect(field).to_be_enabled()
        scanner = page.locator("#assembly-code")
        scanner.fill(KONVERT)
        scanner.press("Enter")
        expect(page.locator("[data-assembly-message]")).to_have_text(
            "Укажите ГТД или выберите «Не указывать»"
        )
        assert state(ready_pipeline, owner, view)["scanned"] == 1
        # Reverting an unsaved edit to the stored choice must release the scanner.
        checkbox.check()
        for expected in (2, 3):
            scanner.fill(KONVERT)
            scanner.press("Enter")
            expect(page.locator("[data-assembly-count]")).to_have_text(f"{expected} из 3")
        expect(page.locator("[data-assembly-message]")).to_contain_text("Ozon обрабатывает сборку")
        run_ready(ready_pipeline)
        run_ready(ready_pipeline)
        expect(page.locator("[data-assembly-message]")).to_have_text("Получаем стикер отправления…")
        assert not labels.calls
        label_job(ready_pipeline)
        label_job(ready_pipeline)
        expect(page.locator("[data-assembly-message]")).to_contain_text(
            "Наклейте и отсканируйте стикер", timeout=12000
        )
        assert assembly.session(owner, UUID(view["id"]))["status"] == "scanning"
        scanner.fill("ii99999999999")
        scanner.press("Enter")
        expect(page.locator("[data-assembly-message].error")).to_have_text(
            "Стикер не соответствует открытому отправлению."
        )
        expect(scanner).to_be_focused()
        scanner.fill("ii50082908916")
        scanner.press("Enter")
        expect(page.locator("[data-assembly-message]")).to_contain_text("Ozon обрабатывает сборку")
        run_ready(ready_pipeline)
        expect(page.locator("[data-assembly-modal]")).to_be_hidden(timeout=12000)
        expect(page.locator("#assembly-home-code")).to_be_focused()
        assert assembly.session(owner, UUID(view["id"]))["status"] == "ready"
        assert not errors
        assert len(remote.ship_calls) == 1
        assert "value" not in page.evaluate("JSON.stringify(sessionStorage)")
        page.screenshot(path="/tmp/ozon-pack-v2-gtd-browser.png", full_page=True)
        browser.close()
