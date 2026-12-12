import json
import re
from datetime import UTC, datetime, timedelta
from functools import partial
from uuid import UUID

import httpx
import pytest
from conftest import login
from sqlalchemy import select
from test_assembly import call
from test_orders import execute
from test_wildberries_edbs import BARCODE, TOKEN, opened
from test_wildberries_edbs import workflow as workflow  # noqa: F401

from pack_v2.infrastructure.jobs import Queue
from pack_v2.infrastructure.models import Job
from pack_v2.integrations.wildberries import access as wb_access
from pack_v2.integrations.wildberries import catalog
from pack_v2.integrations.wildberries.reader import WildberriesReadAdapter
from pack_v2.integrations.wildberries.transport import ANALYTICS_PING, CARDS, WildberriesTransport
from pack_v2.modules.catalog.models import CatalogSync, OfferCode
from pack_v2.modules.orders.models import ShipmentItem

IMAGE = "https://basket-10.wbbasket.ru/vol0/part0/75/images/c246x328/1.webp"
ANOTHER_SIZE = "8885020504447"
GTIN = "04660291070975"
UPDATED = "2026-12-12T10:11:12.123456789Z"


class Content:
    def __init__(self, remote):
        self.remote = remote
        self.cursors = []
        self.denied = False
        self.repeat = False
        self.cards = [
            {
                "nmID": 75,
                "vendorCode": "PF-M02",
                "title": "Муфты Wildberries",
                "needKiz": True,
                "gtin": GTIN,
                "photos": [{"big": "http://127.0.0.1/a", "c246x328": IMAGE}],
                "sizes": [{"skus": [BARCODE]}, {"skus": [ANOTHER_SIZE, BARCODE]}],
            },
            {
                "nmID": 76,
                "vendorCode": "PF-M02",
                "title": "Карточка без фото",
                "photos": [],
                "needKiz": False,
                "sizes": [],
            },
        ]

    def reply(self, request):
        if request.url.path == ANALYTICS_PING:
            assert request.url.host == "seller-analytics-api.wildberries.ru"
            assert request.headers["Authorization"] == TOKEN
            return httpx.Response(200, json={"Status": "OK"})
        if request.url.path != CARDS:
            assert request.url.host == "marketplace-api.wildberries.ru"
            return self.remote(request)
        assert request.url.host == "content-api.wildberries.ru"
        assert request.headers["Authorization"] == TOKEN
        assert request.method == "POST"
        settings = json.loads(request.content)["settings"]
        assert settings["filter"] == {"withPhoto": -1}
        assert settings["sort"] == {"ascending": True}
        cursor = settings["cursor"]
        self.cursors.append(cursor)
        if self.denied:
            return httpx.Response(403, json={"detail": TOKEN})
        start = 0
        if cursor.get("nmID") and not self.repeat:
            assert cursor["updatedAt"] == UPDATED
            start = next(i + 1 for i, card in enumerate(self.cards) if card["nmID"] == cursor["nmID"])
        cards = self.cards[start : start + cursor["limit"]]
        position = {"total": len(cards)}
        if cards:
            position.update(nmID=cards[-1]["nmID"], updatedAt=UPDATED)
        return httpx.Response(200, json={"cards": cards, "cursor": position})


@pytest.fixture
def content(workflow, monkeypatch):
    app, remote, _ = workflow
    wb = Content(remote)
    transport = httpx.MockTransport(wb.reply)
    app.connections.wildberries_reader_factory = partial(
        WildberriesReadAdapter, transport=transport, wait=lambda _: None
    )
    monkeypatch.setattr(
        wb_access,
        "WildberriesTransport",
        partial(WildberriesTransport, transport=transport, wait=lambda _: None),
    )
    monkeypatch.setattr(catalog, "PAGE_SIZE", 2)
    return wb


def test_wb_catalog_pages_and_existing_edbs_assembly(workflow, content, client, owner, db):
    app, _, account = workflow
    current = opened(workflow, owner, db)
    session = current()
    shipment_id = UUID(session["shipment_id"])
    assert session["scanned"] == 1
    with db.transaction() as tx:
        before = app.orders.packing_manifest(tx, shipment_id)

    login(client)
    page = client.get("/products?market=wildberries")
    assert page.status_code == 200
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    queued = client.post("/products/sync", data={"csrf": csrf, "market": "wildberries"})
    assert queued.status_code == 303
    with db.transaction() as tx:
        run_id = tx.scalar(select(CatalogSync.id).where(CatalogSync.account_id == account))
    job = Queue(db).claim(120)
    assert job.kind == "catalog.sync"
    app.catalog.perform(job)
    with db.transaction() as tx:
        run = tx.get(CatalogSync, run_id)
        assert (run.status, run.pages, run.items) == ("succeeded", 2, 2), run.error
        assert {row.kind for row in tx.scalars(select(OfferCode).where(OfferCode.value == GTIN))} == {"gtin"}
        after = app.orders.packing_manifest(tx, shipment_id)
    assert content.cursors == [{"limit": 2}, {"limit": 2, "updatedAt": UPDATED, "nmID": 76}]
    assert before.basis == after.basis
    assert after.items[0].name == "Муфты Wildberries"
    assert after.items[0].image_url == IMAGE
    assert after.items[0].codes == (BARCODE,)
    assert current()["scanned"] == 1
    assert current()["items"][0]["name"] == "Муфты Wildberries"
    assert current()["status"] == "scanning"
    listing = app.catalog.list_offers(owner, account_id=account, state="active")
    cards = {dict(offer.references)["product_id"]: offer for offer in listing.items}
    assert set(cards["75"].codes) == {BARCODE, ANOTHER_SIZE, GTIN}
    assert cards["75"].article == cards["76"].article == "PF-M02"
    assert cards["76"].image_url is None
    assert "Муфты Wildberries" in client.get("/products?market=wildberries").text
    assert client.get("/api/v2/catalog/matching-table.xlsx?market=wildberries").status_code == 200
    shipment = app.orders.shipment(owner, shipment_id).shipment
    assert shipment.items[0].offer_id == cards["75"].id
    assert shipment.items[0].name == "Муфты Wildberries"

    execute(app.orders, owner, account, db)
    with db.transaction() as tx:
        assert tx.scalar(select(ShipmentItem)).offer_id == cards["75"].id
        assert app.orders.packing_manifest(tx, shipment_id).assembly_revision == before.assembly_revision
    assert current()["status"] == "scanning"
    assert call(app.assembly, owner, current(), "prepare")["ok"]


def test_wb_incomplete_page_does_not_hide_saved_cards(workflow, content, owner, db):
    app, _, account = workflow
    execute(app.catalog, owner, account, db)
    content.cards[1]["nmID"] = 77
    content.repeat = True
    run_id, _ = execute(app.catalog, owner, account, db)
    with db.transaction() as tx:
        run = tx.get(CatalogSync, run_id)
        assert run.status == "retrying", run.error
        assert run.items == 2
    listing = app.catalog.list_offers(owner, account_id=account, state="active")
    assert {dict(row.references)["product_id"] for row in listing.items} == {"75", "76", "77"}

    content.repeat = False
    run_id = run.id
    with db.transaction() as tx:
        tx.get(Job, run.job_id).available_at = datetime.now(UTC) - timedelta(seconds=1)
    app.catalog.perform(Queue(db).claim(120))
    assert app.catalog.list_offers(owner, account_id=account, state="missing").total == 1
    assert app.catalog.list_offers(owner, account_id=account, state="active").total == 2


def test_wb_checks_orders_and_content_independently(workflow, content, owner):
    app, _, account = workflow
    content.denied = True
    results = app.connections.verify(owner, account, 0)
    assert {r["code"]: r["status"] for r in results} == {
        "orders": "passed",
        "products": "denied",
        "returns": "passed",
    }
    assert "Контент" in results[1]["message"]
    assert TOKEN not in str(results)
