"""Avito contracts, privacy and durable assembly against a real PostgreSQL database."""

import io
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from avito_remote import BARCODE, INTERNAL, ITEM, POSTING, TRACKING, AvitoRemote
from conftest import login
from pydantic import SecretStr
from pypdf import PdfReader
from sqlalchemy import select
from test_assembly import call
from test_orders import execute

from pack_v2.infrastructure.crypto import SecretBox
from pack_v2.infrastructure.jobs import Queue
from pack_v2.infrastructure.models import Job
from pack_v2.integrations.api import CreateAccount
from pack_v2.integrations.avito.access import AvitoAccessChecker
from pack_v2.integrations.avito.reader import AvitoReadAdapter
from pack_v2.integrations.avito.transport import ITEMS, LABELS, ORDERS, TRANSITION, AvitoTransport
from pack_v2.integrations.contracts import AvitoCredentials
from pack_v2.integrations.instances import OutcomeUnknown
from pack_v2.integrations.public import Connections, ReadError
from pack_v2.integrations.reading import AccountSource
from pack_v2.modules.assembly.public import Assembly
from pack_v2.modules.assembly.readiness import Readiness
from pack_v2.modules.catalog.public import Catalog
from pack_v2.modules.documents.archive import StickerArchive
from pack_v2.modules.documents.public import Documents
from pack_v2.modules.instance_data.public import InstanceData
from pack_v2.modules.marking.public import Marking
from pack_v2.modules.orders.public import Orders
from pack_v2.modules.printing.public import Printing
from pack_v2.modules.returns.public import Returns
from pack_v2.shared.errors import Conflict

CREDS = AvitoCredentials("synthetic-client", SecretStr("synthetic-secret"))


def source():
    return AccountSource(uuid4(), "avito", 1)


@pytest.fixture
def flow(db, settings, owner):
    remote = AvitoRemote(db)
    box = SecretBox(settings.encryption_key.get_secret_value())
    connections = Connections(
        db,
        box,
        None,
        avito_checker=AvitoAccessChecker(transport=remote.transport),
        avito_reader_factory=remote.reader,
        avito_instance_factory=remote.instances,
        avito_shipping_factory=remote.shipping,
        avito_label_factory=remote.labels,
    )
    account = connections.create(owner, "Авито", CREDS.client_id, CREDS.client_secret, marketplace="avito")
    catalog = Catalog(db, connections)
    orders = Orders(db, connections, catalog)
    marks = Marking(box, settings.secret_key.get_secret_value())
    data = InstanceData(db, connections, orders, marks, box)
    docs = Documents(db, connections, orders, box)
    data.documents, docs.instances = docs, data
    ready = Readiness(db, connections, orders, data, documents=docs)
    assembly = Assembly(
        db,
        connections,
        orders,
        box,
        settings.secret_key.get_secret_value(),
        instance_data=data,
        readiness=ready,
        documents=docs,
    )
    archive = StickerArchive(
        db, connections, orders, docs, marks, data, ready, settings.secret_key.get_secret_value()
    )
    printing = Printing(db, assembly, docs, archive, marks, orders, box)
    return assembly, data, remote, account, printing


def work(flow):
    assembly, data, _, _, _ = flow
    with assembly.db.transaction() as tx:
        for row in tx.scalars(select(Job).where(Job.status == "pending")):
            row.available_at = datetime.now(UTC) - timedelta(seconds=1)
    job = Queue(assembly.db).claim(120)
    assert job
    {
        "orders.sync": assembly.orders,
        "instances.discover": data,
        "instances.submit": data,
        "documents.label": assembly.documents,
        "assembly.ready": assembly.readiness,
    }[job.kind].perform(job)
    return job


def until(flow, owner, session, predicate, limit=12):
    for _ in range(limit):
        current = flow[0].session(owner, UUID(session["id"]))
        if predicate(current):
            return current
        work(flow)
    pytest.fail(repr(flow[0].session(owner, UUID(session["id"]))))


def prepare(flow, owner, *, mapped=True):
    assembly, _, _, account, _ = flow
    catalog = assembly.orders.catalog
    execute(catalog, owner, account, assembly.db)
    execute(assembly.orders, owner, account, assembly.db)
    if mapped:
        card = catalog.workspace.find_offers(owner, ITEM)["items"][0]
        catalog.workspace.save(
            owner,
            uuid4(),
            offer_id=UUID(card["id"]),
            offer_revision=card["revision"],
            name="",
            use_source_name=True,
            use_source_article=True,
            codes=[BARCODE],
        )


def opened(flow, owner, *, code=TRACKING):
    prepare(flow, owner)
    first = flow[0].open(owner, uuid4(), code=code)
    assert first["ok"], first
    work(flow)
    next_ = call(flow[0], owner, first["session"], "activate")
    assert next_.get("pending"), next_
    work(flow)
    next_ = call(flow[0], owner, next_["session"], "activate")
    assert next_["ok"], next_
    return next_["session"]


def test_credentials_checker_and_scoped_identity(flow, owner, db):
    connections, account = flow[0].connections, flow[3]
    checked = connections.verify(owner, account, 0)
    assert {c["status"] for c in checked} == {"passed"}
    with pytest.raises(Conflict):
        connections.create(owner, "Duplicate", CREDS.client_id, CREDS.client_secret, marketplace="avito")
    listed = connections.list_accounts(owner)[0]
    assert listed.marketplace == "avito" and listed.client_id == CREDS.client_id and listed.key_saved
    assert "synthetic-secret" not in repr(listed)
    with db.engine.connect() as conn:
        assert (
            CREDS.client_secret.get_secret_value().encode()
            not in repr(conn.execute(select(Job)).all()).encode()
        )
    assert len(connections.sync_accounts()) == 1
    with connections.reader(owner, account) as reader:
        page = next(reader.iter_catalog())
    assert page.items[0].barcodes == () and page.items[0].article == ITEM
    assert page.items[0].image_url is None


@pytest.mark.parametrize("code", [POSTING, INTERNAL, TRACKING, "0000555666"])
def test_native_ids_and_tracking_open_same_order(flow, owner, code):
    session = opened(flow, owner, code=code)
    assert session["marketplace"] == "avito" and session["market_title"] == "Авито"
    assert session["posting_number"] == POSTING and session["need"] == 1
    assert session["data"]["can_verify"] and not session["layout"]["editable"]
    assert not session["data"]["items"][session["items"][0]["id"]]["cis"]
    assert all(label["status"] == "waiting_ready" for label in session["labels"])
    assert not any(c[1] == TRANSITION or c[1] == LABELS for c in flow[2].calls)


def test_ready_readback_original_label_print_and_final_sticker(flow, owner):
    session = opened(flow, owner)
    scanned = call(flow[0], owner, session, "scan", BARCODE)
    assert scanned["ok"], scanned
    session = scanned["session"]
    result = call(flow[0], owner, session, "complete")
    assert result["ok"], result
    assert flow[2].confirm_count == 0
    session = until(
        flow,
        owner,
        result["session"],
        lambda s: s["status"] == "ready" and any(label["status"] == "ready" for label in s["labels"]),
    )
    assert flow[2].confirm_count == 1
    assert flow[2].raw["status"] == "ready_to_ship"
    label = session["labels"][0]
    pdf, name = flow[0].documents.file(owner, UUID(label["id"]), label["generation"])
    assert (
        name.startswith("avito-") and "ORIGINAL AVITO" in PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
    )
    plans = flow[4].plan(owner, UUID(session["id"]))["jobs"]
    assert len(plans) == 1 and plans[0]["kind"] == "avito:label"
    assert flow[4].plan(owner, UUID(session["id"]))["jobs"] == plans
    assert flow[2].confirm_count == 1 and flow[2].raw["availableActions"][0]["name"] == "perform"


@pytest.mark.parametrize("applied", [True, False])
@pytest.mark.parametrize("timeout", [True, False])
def test_unknown_confirm_never_replayed(flow, owner, applied, timeout):
    session = opened(flow, owner)
    session = call(flow[0], owner, session, "scan", BARCODE)["session"]
    flow[2].apply, flow[2].timeout = applied, timeout
    result = call(flow[0], owner, session, "complete")
    assert result["ok"], result
    for _ in range(6):
        work(flow)
        current = flow[0].session(owner, UUID(session["id"]))
        if current["status"] == "ready":
            break
    assert (current["status"] == "ready") is applied
    assert flow[2].confirm_count == 1
    if not applied:
        assert "Авито" in current["readiness"]["message"]


def test_ready_order_adopted_without_confirm(flow, owner):
    flow[2].ready()
    session = opened(flow, owner)
    session = call(flow[0], owner, session, "scan", BARCODE)["session"]
    result = call(flow[0], owner, session, "complete")
    assert result["ok"], result
    until(flow, owner, result["session"], lambda s: s["status"] == "ready")
    assert flow[2].confirm_count == 0


def test_changed_composition_blocks_confirm(flow, owner):
    session = opened(flow, owner)
    session = call(flow[0], owner, session, "scan", BARCODE)["session"]
    result = call(flow[0], owner, session, "complete")
    assert result["ok"]
    flow[2].raw["items"][0]["count"] = 2
    work(flow)
    current = flow[0].session(owner, UUID(session["id"]))
    assert current["status"] != "ready" and flow[2].confirm_count == 0


def test_unmapped_item_does_not_accept_arbitrary_barcode(flow, owner):
    prepare(flow, owner, mapped=False)
    first = flow[0].open(owner, uuid4(), code=POSTING)
    assert first["ok"]
    work(flow)
    result = call(flow[0], owner, first["session"], "activate")
    if result.get("pending"):
        work(flow)
        result = call(flow[0], owner, result["session"], "activate")
    assert not result["ok"] and flow[2].confirm_count == 0


def test_returns_all_dates_and_missing_is_not_receipt(flow, owner, db):
    prepare(flow, owner)
    assembly, data, remote, account, _ = flow
    returns = Returns(
        db,
        assembly.connections,
        assembly.orders,
        assembly.orders.catalog,
        data.marking,
        data,
        assembly.readiness,
        assembly,
    )
    remote.raw.update(status="on_return", availableActions=[])
    remote.raw["returnPolicy"] = {"returnStatus": "ready_for_pickup", "trackingNumber": "RETURN-123"}
    returns.request_sync(owner, account)
    job = Queue(db).claim(120)
    assert job.kind == "returns.sync"
    returns.perform(job)
    record = returns.listing(owner)["items"][0]
    assert record["linked"] and record["posting_number"] == POSTING
    assert "PRIVATE" not in repr(record)
    remote.raw["status"] = "closed"
    returns.request_sync(owner, account)
    returns.perform(Queue(db).claim(120))
    assert returns.listing(owner)["total"] == 0
    unknown = returns.listing(owner, state="unknown")["items"][0]
    assert unknown["received_at"] is None
    assert not any(c[1] == TRANSITION for c in remote.calls)


def test_api_secrets_fields_and_account_ui(client, owner, db):
    login(client)
    csrf = client.get("/api/v2/me").json()["csrf"]
    payload = {
        "marketplace": "avito",
        "title": "Авито",
        "client_id": "synthetic-client",
        "client_secret": "synthetic-secret",
    }
    response = client.post("/api/v2/accounts", json=payload, headers={"x-csrf-token": csrf})
    assert response.status_code == 201, response.text
    listing = client.get("/api/v2/accounts").text
    assert "synthetic-secret" not in listing
    page = client.get("/settings?tab=accounts")
    assert "Авито" in page.text and "Новый Client secret" in page.text
    assert "synthetic-secret" not in page.text
    payload["api_key"] = "wrong-market-field"
    assert client.post("/api/v2/accounts", json=payload, headers={"x-csrf-token": csrf}).status_code == 422


def test_schema_accounts_and_secret_validation():
    assert CreateAccount(marketplace="avito", title="Авито", client_id="opaque-id", client_secret="secret")
    for values in ({"api_key": "secret"}, {"client_secret": "secret", "business_id": "123"}):
        with pytest.raises(ValueError):
            CreateAccount(marketplace="avito", title="Авито", client_id="opaque-id", **values)


def test_transport_auth_refresh_no_cross_origin_and_one_attempt():
    requests = []

    def handle(request):
        requests.append(request)
        if request.url.path == "/token":
            assert "authorization" not in request.headers
            return httpx.Response(200, json={"access_token": "token", "expires_in": 86400})
        if request.url.path == TRANSITION:
            raise httpx.ReadTimeout("synthetic")
        return httpx.Response(302, headers={"location": "https://attacker.invalid/"})

    client = AvitoTransport(CREDS, transport=httpx.MockTransport(handle), wait=lambda _: None)
    try:
        with pytest.raises(ValueError):
            client.read("https://attacker.invalid/")
        with pytest.raises(ReadError):
            client.read(ORDERS)
        assert all(r.url.host == "api.avito.ru" for r in requests)
        with pytest.raises(OutcomeUnknown):
            client.confirm(INTERNAL)
        assert len([r for r in requests if r.url.path == TRANSITION]) == 1
    finally:
        client.close()
    assert client.token is None


@pytest.mark.parametrize("status", [401, 403, 429, 503])
def test_safe_errors_never_echo_remote_secrets(status):
    def handle(request):
        if request.url.path == "/token":
            return httpx.Response(200, json={"access_token": "secret-token", "expires_in": 86400})
        return httpx.Response(
            status, json={"error": "PRIVATE BUYER synthetic-secret"}, headers={"retry-after": "30"}
        )

    client = AvitoTransport(CREDS, transport=httpx.MockTransport(handle), attempts=1)
    try:
        with pytest.raises(ReadError) as caught:
            client.read(ORDERS)
        assert "Авито" in str(caught.value) and "PRIVATE" not in str(caught.value)
        assert caught.value.status == status
    finally:
        client.close()


def test_exact_search_rejects_ambiguous_aliases():
    remote = AvitoRemote()
    extra = deepcopy(remote.raw)
    extra.update(id="5000000000000001", marketplaceId="7000000000000001")
    remote.extra.append(extra)
    with remote.reader(source(), CREDS) as reader:
        with pytest.raises(Conflict):
            reader.find_shipment_by_barcode(TRACKING)
        assert reader.find_shipment_by_barcode("AVExact12345") is None


@pytest.mark.parametrize("has_more,rows", [(True, []), ("true", []), (False, None)])
def test_incomplete_pages_never_finish_successfully(has_more, rows):
    def handle(request):
        if request.url.path == "/token":
            return httpx.Response(200, json={"access_token": "token", "expires_in": 86400})
        return httpx.Response(200, json={"orders": rows, "hasMore": has_more})

    with AvitoReadAdapter(source(), CREDS, transport=httpx.MockTransport(handle)) as reader:
        with pytest.raises(ReadError):
            list(reader.iter_shipments(datetime.now(UTC), datetime.now(UTC)))


def test_cancel_before_intent_does_not_change_avito(flow, owner):
    session = opened(flow, owner)
    session = call(flow[0], owner, session, "scan", BARCODE)["session"]
    result = call(flow[0], owner, session, "complete")
    cancelled = call(flow[0], owner, result["session"], "cancel")
    assert cancelled["ok"] and cancelled["session"]["status"] == "cancelled"
    work(flow)
    assert flow[2].confirm_count == 0 and flow[2].raw["status"] == "on_confirmation"


def test_key_rotation_fences_pending_confirm(flow, owner):
    session = opened(flow, owner)
    session = call(flow[0], owner, session, "scan", BARCODE)["session"]
    result = call(flow[0], owner, session, "complete")
    assert result["ok"]
    connection = flow[0].connections
    account = connection.list_accounts(owner)[0]
    connection.update(
        owner, account.id, account.revision, account.title, client_secret=SecretStr("rotated-secret")
    )
    work(flow)
    assert flow[2].confirm_count == 0


@pytest.mark.parametrize("required", [True, False])
def test_unknown_required_action_is_never_silently_confirmed(flow, owner, required):
    prepare(flow, owner)
    flow[2].raw["availableActions"].append({"name": "provide_document", "required": required})
    first = flow[0].open(owner, uuid4(), code=POSTING)
    work(flow)
    result = call(flow[0], owner, first["session"], "activate")
    work(flow)
    result = call(flow[0], owner, result["session"], "activate")
    assert result["ok"] is not required
    assert flow[2].confirm_count == 0


@pytest.mark.parametrize("attribute", ["pdf_bad", "pdf_pending"])
def test_invalid_or_pending_label_is_not_printable(flow, owner, attribute):
    flow[2].ready()
    setattr(flow[2], attribute, True)
    session = opened(flow, owner)
    assert not session["labels"]
    session = call(flow[0], owner, session, "scan", BARCODE)["session"]
    for _ in range(2):
        work(flow)
    session = flow[0].session(owner, UUID(session["id"]))
    assert session["labels"] and all(label["status"] != "ready" for label in session["labels"])
    assert flow[4].plan(owner, UUID(session["id"]))["jobs"] == []


def test_catalog_pagination_uses_99_and_detects_repeated_pages():
    calls, waited = [], []

    def handle(request):
        if request.url.path == "/token":
            return httpx.Response(200, json={"access_token": "token", "expires_in": 86400})
        assert request.url.path == ITEMS and request.url.params["per_page"] == "99"
        calls.append(request.url.params["page"])
        return httpx.Response(
            200, json={"resources": [{"id": index, "title": f"Item {index}"} for index in range(1, 100)]}
        )

    with AvitoReadAdapter(
        source(), CREDS, transport=httpx.MockTransport(handle), wait=waited.append
    ) as reader:
        with pytest.raises(ReadError) as error:
            list(reader.iter_catalog())
    assert error.value.kind == "pagination" and calls == ["1", "2"] and waited == [2.5]


@pytest.mark.parametrize("status", ["ready_to_pickup", "ready_for_pickup"])
def test_return_ready_status_variants_and_old_order(status):
    remote = AvitoRemote()
    remote.raw.update(status="on_return", availableActions=[])
    remote.raw["returnPolicy"] = {"returnStatus": status}
    with remote.reader(source(), CREDS) as reader:
        pages = list(reader.iter_returns(datetime.now(UTC), datetime.now(UTC)))
    assert pages[0].items[0].state == "pickup"
    assert all("dateFrom" not in call[3] for call in remote.calls)


def test_token_refresh_is_bounded_and_cached():
    counts = {"token": 0, "orders": 0}

    def handle(request):
        if request.url.path == "/token":
            counts["token"] += 1
            return httpx.Response(200, json={"access_token": f"token-{counts['token']}", "expires_in": 86400})
        counts["orders"] += 1
        if request.headers["authorization"] == "Bearer token-1":
            return httpx.Response(401)
        return httpx.Response(200, json={"orders": [], "hasMore": False})

    client = AvitoTransport(CREDS, transport=httpx.MockTransport(handle))
    try:
        assert client.read(ORDERS)["orders"] == []
        assert client.read(ORDERS)["orders"] == []
        assert counts == {"token": 2, "orders": 3}
    finally:
        client.close()


def test_native_marketplace_id_change_never_downloads_original_label(flow, owner):
    flow[2].ready()
    session = opened(flow, owner)
    session = call(flow[0], owner, session, "scan", BARCODE)["session"]
    work(flow)  # Durable generation task, before polling the original PDF.
    flow[2].raw["marketplaceId"] = "7000000000000099"
    work(flow)
    current = flow[0].session(owner, UUID(session["id"]))
    assert all(label["status"] != "ready" for label in current["labels"])
    assert not any(call[1].endswith("/download") for call in flow[2].calls)


def test_avito_printer_migration_preserves_existing_profiles(flow, owner, settings, db):
    from alembic import command
    from sqlalchemy import text

    from pack_v2.cli import migration_config
    from pack_v2.modules.printing.models import PrintSettings

    setup = flow[4].settings(owner)
    rows = setup["profiles"]
    rows[0].update(printer="Existing printer", gap=2, x=3, y=-1)
    saved = flow[4].save(owner, setup["revision"], True, True, rows)
    old = [row for row in saved["profiles"] if row["kind"] != "avito:label"]
    command.downgrade(migration_config(settings), "0016_catalog_workspace")
    try:
        command.upgrade(migration_config(settings), "head")
        with db.transaction() as tx:
            actual = tx.scalar(select(PrintSettings)).profiles
        assert [row for row in actual if row["kind"] != "avito:label"] == old
        avito = next(row for row in actual if row["kind"] == "avito:label")
        assert (avito["width"], avito["height"]) == (100, 150)
        with db.engine.connect() as conn:
            from pack_v2.bootstrap.app import SCHEMA_REVISION

            assert conn.scalar(text("SELECT version_num FROM pack_v2.alembic_version")) == SCHEMA_REVISION
    finally:
        command.upgrade(migration_config(settings), "head")


def test_return_receipt_act_is_explicit_and_uses_all_order_items(flow, owner, db):
    prepare(flow, owner)
    assembly, data, remote, account, _ = flow
    returns = Returns(
        db,
        assembly.connections,
        assembly.orders,
        assembly.orders.catalog,
        data.marking,
        data,
        assembly.readiness,
        assembly,
    )
    remote.raw.update(status="on_return", availableActions=[])
    remote.raw["returnPolicy"] = {"returnStatus": "ready_for_pickup"}
    returns.request_sync(owner, account)
    returns.perform(Queue(db).claim(120))
    record = returns.listing(owner)["items"][0]
    act = returns.create_act(owner, uuid4(), account, datetime.now(UTC).date(), [UUID(record["id"])])["act"]
    assert len(act["lines"]) == 1 and act["lines"][0]["quantity"] == 1
    assert act["lines"][0]["posting_number"] == POSTING
    assert returns.listing(owner)["items"][0]["received_at"] is None


def test_unsupported_split_is_blocked_by_backend(flow, owner):
    session = opened(flow, owner)
    uid = session["layout"]["units"][0]["id"]
    result = call(flow[0], owner, session, "layout", [[uid]])
    assert not result["ok"] and "Авито" in result["message"]
    assert result["session"]["revision"] == session["revision"]
    assert flow[2].confirm_count == 0


def test_read_only_preflight_failure_does_not_consume_confirm_intent(flow, owner):
    from pack_v2.modules.assembly.models import AssemblyDispatch

    assembly = flow[0]
    session = opened(flow, owner)
    session = call(assembly, owner, session, "scan", BARCODE)["session"]
    result = call(assembly, owner, session, "complete")
    assert result["ok"]
    original = assembly.connections.avito_shipping_factory

    def fail_prepare(source, credentials, **kwargs):
        client = original(source, credentials, **kwargs)

        def prepare(_):
            raise ReadError("unavailable", marketplace="avito", status=503)

        client.prepare = prepare
        return client

    assembly.connections.avito_shipping_factory = fail_prepare
    work(flow)
    with assembly.db.transaction() as tx:
        row = tx.scalar(select(AssemblyDispatch))
        assert row.ship_started_at is None and row.send_count == 0
    assert flow[2].confirm_count == 0
    assembly.connections.avito_shipping_factory = original
    until(flow, owner, result["session"], lambda s: s["status"] == "ready")
    assert flow[2].confirm_count == 1


def test_oauth_process_cache_reuses_tokens_and_isolates_rotated_credentials():
    from pack_v2.integrations.avito.tokens import TokenCache

    cache, issued = TokenCache(capacity=2), []

    def handle(request):
        if request.url.path == "/token":
            issued.append(request.content)
            return httpx.Response(200, json={"access_token": f"cached-{len(issued)}", "expires_in": 86400})
        assert request.url.path == ORDERS
        return httpx.Response(200, json={"orders": [], "hasMore": False})

    transport = httpx.MockTransport(handle)
    for credentials in (CREDS, CREDS, AvitoCredentials(CREDS.client_id, SecretStr("rotated")), CREDS):
        client = AvitoTransport(credentials, transport=transport, token_cache=cache)
        try:
            client.read(ORDERS)
        finally:
            client.close()
    assert len(issued) == 2
    assert "synthetic-secret" not in repr(cache.entries) and "cached-" not in repr(cache.entries)
    assert len(cache.entries) == 2


@pytest.mark.parametrize("ready", [True, False])
def test_missing_actions_never_invent_permission_to_confirm(ready):
    remote = AvitoRemote()
    if ready:
        remote.ready()
    remote.raw.pop("availableActions")
    with remote.shipping(source(), CREDS, resolver=lambda account, number: INTERNAL) as client:
        fresh = client.discover(POSTING)
        payload = {"posting_number": POSTING, "internal_id": INTERNAL, "products": fresh.posting["products"]}
        if ready:
            assert client.prepare(payload) is False
        else:
            with pytest.raises(Conflict):
                client.prepare(payload)
    assert remote.confirm_count == 0
