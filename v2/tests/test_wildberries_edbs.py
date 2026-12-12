"""Wildberries orders remain scannable after confirming them, and writes reconcile by readback."""

import base64
import io
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from conftest import login
from instance_remote import GTD, mark
from pydantic import SecretStr
from pypdf import PdfReader
from sqlalchemy import select
from test_assembly import call

from pack_v2.infrastructure.jobs import Queue
from pack_v2.infrastructure.models import Job
from pack_v2.integrations.contracts import WildberriesCredentials
from pack_v2.integrations.reading import AccountSource
from pack_v2.integrations.wildberries.instances import WildberriesInstanceAdapter
from pack_v2.integrations.wildberries.reader import WildberriesReadAdapter
from pack_v2.integrations.wildberries.transport import BASE, BATCH, CLIENT, DATES, META, NEW, STATUS
from pack_v2.modules.orders.models import OrderSync, Shipment

MARK = mark()
NUMBER = 781253741
OTHER = 781253742
BARCODE = "8885020504446"
STICKER = f"WB-{NUMBER}"
BUYER_CODE = "012345"
ADDRESS = "Тестовый адрес доставки"
TOKEN = (
    "test."
    + base64.urlsafe_b64encode(json.dumps({"sid": str(uuid4())}).encode()).decode().rstrip("=")
    + ".test"
)


class Remote:
    def __init__(self):
        self.status = "new"
        self.lost = set()
        self.meta = {}
        self.mark_decision = "sgtinIntroduced"
        self.calls = []

    def __call__(self, request):
        assert request.headers["Authorization"] == TOKEN
        path = request.url.path
        payload = json.loads(request.content) if request.content else None
        self.calls.append((path, payload))
        if path == NEW:
            created = datetime.now(UTC).isoformat()
            new = {
                "id": NUMBER,
                "deliveryType": "edbs",
                "article": "PF-M02",
                "nmId": 75,
                "skus": [BARCODE],
                "orderUid": "basket",
                "rid": "srid",
                "warehouseId": 12345,
                "createdAt": created,
                "address": {"fullAddress": ADDRESS},
                "requiredMeta": list(self.meta) or None,
                "options": {"isB2b": "customsDeclaration" in self.meta},
            }
            other = {**new, "id": OTHER, "deliveryType": "dbs"}
            return httpx.Response(200, json={"orders": [new, other] if self.status == "new" else [other]})
        if path == BASE:
            return httpx.Response(200, json={"orders": [], "next": 0})
        if path == STATUS:
            assert payload == {"ordersIds": [NUMBER]}
            status = {"receive": "sold", "reject": "canceled_by_client"}.get(self.status, "waiting")
            return httpx.Response(
                200,
                json={
                    "orders": [
                        {"orderId": NUMBER, "supplierStatus": self.status, "wbStatus": status, "errors": []},
                    ]
                },
            )
        if path == DATES:
            assert payload == {"orders": [NUMBER]}
            return httpx.Response(
                200,
                json={
                    "orders": [
                        {"id": NUMBER, "dDate": "2026-12-12", "dTimeFrom": "12:00", "dTimeTo": "14:00"},
                    ]
                },
            )
        if path == CLIENT:
            assert payload == {"orders": [NUMBER]}
            return httpx.Response(
                200,
                json={
                    "orders": [
                        {"orderID": NUMBER, "firstName": "Тест", "phone": "+71112223344", "phoneCode": 987},
                    ]
                },
            )
        if path == META:
            assert payload == {"ordersIds": [NUMBER]}
            return httpx.Response(
                200,
                json={
                    "orders": [
                        {
                            "orderId": NUMBER,
                            "isError": False,
                            "metaDetails": [
                                {"key": key, "value": value, "decision": decision}
                                for key, (value, decision) in self.meta.items()
                            ],
                        },
                    ]
                },
            )
        suffix = path.removeprefix(BATCH)
        if suffix == "/meta/sgtin":
            assert self.status == "confirm"
            assert payload == {"orders": [{"orderId": NUMBER, "sgtins": [MARK]}]}
            self.meta["sgtin"] = (MARK, self.mark_decision)
        elif suffix == "/meta/customs-declaration":
            assert self.status == "confirm"
            assert payload == {
                "orders": [{"orderId": NUMBER, "customsDeclaration": GTD, "originCountryCode": "643"}]
            }
            self.meta.update(customsDeclaration=(GTD, "filled"), originCountryCode=("643", "filled"))
        else:
            assert suffix in ("/status/confirm", "/status/deliver", "/status/receive", "/status/reject")
            wanted = suffix.rsplit("/", 1)[-1]
            if wanted in ("receive", "reject"):
                assert self.status == "deliver"
                assert payload == {"orders": [{"orderId": NUMBER, "code": BUYER_CODE}]}
            else:
                assert self.status == {"confirm": "new", "deliver": "confirm"}[wanted]
                assert payload == {"ordersIds": [NUMBER]}
            self.status = wanted
        if suffix in self.lost:
            self.lost.remove(suffix)
            raise httpx.ReadTimeout("Lost after applying", request=request)
        return httpx.Response(200, json={"results": [{"orderId": NUMBER, "isError": False}]})


@pytest.fixture
def workflow(client, owner):
    app = client.app.state
    remote = Remote()
    transport = httpx.MockTransport(remote)
    app.connections.wildberries_reader_factory = lambda *args, **kwargs: WildberriesReadAdapter(
        *args, transport=transport, wait=lambda _: None, **kwargs
    )
    app.connections.wildberries_instance_factory = lambda *args, **kwargs: WildberriesInstanceAdapter(
        *args, transport=transport, wait=lambda _: None, **kwargs
    )
    account_id = app.connections.create(owner, "WB", None, SecretStr(TOKEN), marketplace="wildberries")
    return app, remote, account_id


def work(app, db):
    with db.transaction() as tx:
        for row in tx.scalars(select(Job).where(Job.status == "pending")):
            row.available_at = datetime.now(UTC) - timedelta(seconds=1)
    job = Queue(db).claim(120)
    assert job is not None
    actor = {
        "orders.sync": app.orders,
        "orders.operation": app.operations,
        "instances.discover": app.instance_data,
        "instances.submit": app.instance_data,
        "assembly.ready": app.readiness,
        "documents.label": app.documents,
    }[job.kind]
    if job.kind == "orders.sync":
        result = actor.perform(job)
        if result:
            app.assembly.continue_opening(result)
    else:
        actor.perform(job)
    return job


def until(app, db, check, limit=12):
    for _ in range(limit):
        if check():
            return
        work(app, db)
    assert check()


def opened(workflow, owner, db):
    app, remote, account = workflow
    run = app.orders.request_sync(owner, account)[0]
    assert work(app, db).kind == "orders.sync"
    with db.transaction() as tx:
        row = tx.get(OrderSync, run)
        assert row.status == "succeeded", row.error
        shipment = tx.scalar(select(Shipment))
        assert shipment.encrypted_delivery and ADDRESS.encode() not in shipment.encrypted_delivery
        assert len(list(tx.scalars(select(Shipment)))) == 1
    result = app.assembly.open(owner, uuid4(), code=BARCODE)
    assert result["ok"], result
    sid = UUID(result["session"]["id"])

    def current():
        return app.assembly.session(owner, sid)

    work(app, db)
    activation = call(app.assembly, owner, current(), "activate")
    if activation.get("pending"):
        work(app, db)
        activation = call(app.assembly, owner, current(), "activate")
    assert activation["ok"], activation
    view = current()
    assert view["status"] == "scanning", view
    assert not view["labels"] and remote.status == "new"
    return current


@pytest.mark.parametrize("result", ["receive", "reject"])
def test_edbs_flow_with_internal_label_and_durable_delivery(workflow, owner, db, client, result):
    app, remote, _ = workflow
    view = opened(workflow, owner, db)
    assert view()["scanned"] == 1
    assert not call(app.assembly, owner, view(), "scan", STICKER)["ok"]
    assert not call(app.assembly, owner, view(), "complete")["ok"]
    assert call(app.assembly, owner, view(), "prepare")["ok"]
    remote.lost.add("/status/confirm")
    until(app, db, lambda: any(label["status"] == "ready" for label in view()["labels"]))
    assert remote.status == "confirm"
    assert sum(path == BATCH + "/status/confirm" for path, _ in remote.calls) == 1
    sticker = view()["labels"][0]
    pdf, name = app.documents.file(owner, UUID(sticker["id"]), sticker["generation"])
    assert name.startswith("wildberries-")
    assert STICKER in PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
    assert app.printing.plan(owner, UUID(view()["id"]))["jobs"][0]["kind"] == "wildberries:label"
    assert call(app.assembly, owner, view(), "scan", STICKER)["ok"]
    until(app, db, lambda: view()["status"] == "ready")
    shipment_id = UUID(view()["shipment_id"])
    login(client)
    detail = client.get(f"/orders/{shipment_id}")
    assert detail.status_code == 200 and ADDRESS in detail.text
    assert "Передать в доставку" in detail.text
    contact = client.get(f"/api/v2/orders/{shipment_id}/wildberries-contact")
    assert contact.headers["cache-control"] == "no-store"
    assert contact.json()["extension"] == "987"
    remote.lost.add("/status/deliver")
    operation = UUID(app.operations.request(owner, uuid4(), "dispatch", [shipment_id])["operation_ids"][0])
    until(app, db, lambda: app.operations.status(owner, [operation])[0]["status"] == "succeeded")
    assert sum(path == BATCH + "/status/deliver" for path, _ in remote.calls) == 1
    assert remote.status == "deliver"
    operation = UUID(
        app.operations.request(
            owner,
            uuid4(),
            result,
            [shipment_id],
            confirmation_code=BUYER_CODE,
        )["operation_ids"][0]
    )
    until(app, db, lambda: app.operations.status(owner, [operation])[0]["status"] == "succeeded")
    assert remote.status == result


@pytest.mark.parametrize("decision", ["sgtinIntroduced", "sgtinNotFound"])
def test_edbs_mark_readback_controls_label(workflow, owner, db, decision):
    app, remote, account = workflow
    remote.meta.update(
        sgtin=(None, "required"), customsDeclaration=(None, "required"), originCountryCode=(None, "required")
    )
    remote.mark_decision = decision
    view = opened(workflow, owner, db)
    assert view()["scanned"] == 1
    assert call(app.assembly, owner, view(), "scan", MARK)["ok"]
    unit = UUID(view()["data"]["items"][view()["items"][0]["id"]]["units"][0]["id"])
    assert call(app.assembly, owner, view(), "gtd", unit, GTD)["ok"]
    assert call(app.assembly, owner, view(), "extra", unit, "origin_country", "643")["ok"]
    assert not view()["labels"] and remote.status == "new"
    if decision == "sgtinIntroduced":
        remote.lost.add("/meta/customs-declaration")
        until(app, db, lambda: any(label["status"] == "ready" for label in view()["labels"]))
        assert view()["data"]["can_verify"]
        assert sum(path == BATCH + "/meta/customs-declaration" for path, _ in remote.calls) == 1
    else:
        until(app, db, lambda: view()["data"]["status"] == "rejected")
        item = view()["data"]["items"][view()["items"][0]["id"]]
        assert item["mark_status"] == "rejected"
        assert item["units"][0]["market_cis_status"] == decision
        assert not view()["labels"]
        assert not any(path == BATCH + "/meta/customs-declaration" for path, _ in remote.calls)
    assert sum(path == BATCH + "/meta/sgtin" for path, _ in remote.calls) == 1
    assert app.connections.list_accounts(owner)[0].id == account


def test_edbs_history_uses_cursor_and_filters_other_dbs_models():
    account = AccountSource(uuid4(), "wildberries", 1)
    since = datetime(2026, 12, 1, tzinfo=UTC)
    until = since + timedelta(days=7)
    history = {
        "id": NUMBER,
        "deliveryType": "edbs",
        "article": "PF-M02",
        "nmId": 75,
        "skus": [BARCODE],
        "warehouseId": 12345,
        "createdAt": since.isoformat(),
    }
    queries = []

    def respond(request):
        path = request.url.path
        if path == NEW:
            return httpx.Response(200, json={"orders": []})
        if path == STATUS:
            assert json.loads(request.content) == {"ordersIds": [NUMBER]}
            return httpx.Response(
                200,
                json={
                    "orders": [
                        {"orderId": NUMBER, "supplierStatus": "receive", "wbStatus": "sold", "errors": []},
                    ]
                },
            )
        assert path == BASE
        params = request.url.params
        assert int(params["dateFrom"]) == int(since.timestamp())
        assert int(params["dateTo"]) == int(until.timestamp())
        queries.append(params["next"])
        if params["next"] == "0":
            return httpx.Response(
                200,
                json={
                    "orders": [history, {**history, "id": OTHER, "deliveryType": "dbsPickupPoint"}],
                    "next": 123,
                },
            )
        return httpx.Response(200, json={"orders": [], "next": 123})

    with WildberriesReadAdapter(
        account,
        WildberriesCredentials(SecretStr(TOKEN)),
        transport=httpx.MockTransport(respond),
        wait=lambda _: None,
    ) as reader:
        pages = tuple(reader.iter_shipments(since, until, states=None))
    assert queries == ["0", "123"]
    assert pages[-1].is_last
    assert [(r.source_id, r.state) for page in pages for r in page.items] == [(str(NUMBER), "delivered")]
