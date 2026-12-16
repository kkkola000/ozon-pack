"""Synthetic Avito contract. No credentials or customer data from production."""

import json
from copy import deepcopy
from urllib.parse import parse_qs

import httpx
from fpdf import FPDF

from pack_v2.integrations.avito.documents import AvitoLabelAdapter
from pack_v2.integrations.avito.instances import AvitoInstanceAdapter
from pack_v2.integrations.avito.reader import AvitoReadAdapter
from pack_v2.integrations.avito.shipping import AvitoShippingAdapter
from pack_v2.integrations.avito.transport import ITEMS, LABELS, ORDERS, TRANSITION

INTERNAL = "5000000000000000"
POSTING = "7000000000000000"
ITEM = "2799377316"
TRACKING = "AV-Exact-12345"
BARCODE = "own-avito-chair"
TASK = "avito-task-12345678-1234-1234-1234-123456789abc"


class AvitoRemote:
    def __init__(self, db=None):
        self.db, self.calls = db, []
        self.confirm_count, self.tokens = 0, 0
        self.apply, self.timeout, self.denied = True, False, False
        self.pdf_pending, self.pdf_bad = False, False
        self.raw = {
            "id": INTERNAL,
            "marketplaceId": POSTING,
            "status": "on_confirmation",
            "availableActions": [
                {"name": "confirm", "required": True},
                {"name": "reject", "required": False},
            ],
            "createdAt": "2025-01-01T10:00:00Z",
            "delivery": {
                "serviceType": "pvz",
                "serviceName": "СДЭК",
                "dispatchNumber": "0000555666",
                "trackingNumber": TRACKING,
                "buyerInfo": {"fullName": "PRIVATE BUYER", "phoneNumber": "PRIVATE PHONE"},
                "terminalInfo": {"code": "MSK-1", "address": "ПВЗ на Складской"},
            },
            "items": [
                {
                    "avitoId": ITEM,
                    "id": "SELLER-ART",
                    "title": "Стульчик Авито",
                    "count": 1,
                    "prices": {"price": 4990, "total": 4990},
                }
            ],
            "schedules": {"shipTill": "2027-01-01T12:00:00Z"},
            "returnPolicy": None,
        }
        self.card = {"id": int(ITEM), "title": "Стульчик Авито", "status": "active"}
        self.extra = []
        self.transport = httpx.MockTransport(self.handle)

    def factory(self, adapter, source, credentials, **kwargs):
        return adapter(source, credentials, transport=self.transport, wait=lambda _: None, **kwargs)

    def reader(self, source, credentials, **kwargs):
        return self.factory(AvitoReadAdapter, source, credentials, **kwargs)

    def instances(self, source, credentials, **kwargs):
        return self.factory(AvitoInstanceAdapter, source, credentials, **kwargs)

    def shipping(self, source, credentials, **kwargs):
        return self.factory(AvitoShippingAdapter, source, credentials, **kwargs)

    def labels(self, source, credentials, **kwargs):
        return self.factory(AvitoLabelAdapter, source, credentials, **kwargs)

    def ready(self):
        self.raw["status"] = "ready_to_ship"
        self.raw["availableActions"] = [{"name": "perform", "required": True}]

    def handle(self, request):
        if self.db:
            assert self.db.engine.pool.checkedout() == 0, "No DB transaction during HTTP"
        path = request.url.path
        if path == "/token":
            assert request.method == "POST" and "authorization" not in request.headers
            form = parse_qs(request.content.decode())
            assert form == {
                "grant_type": ["client_credentials"],
                "client_id": ["synthetic-client"],
                "client_secret": ["synthetic-secret"],
            }
            self.tokens += 1
            return httpx.Response(200, json={"access_token": "synthetic-token", "expires_in": 86400})
        assert request.headers["authorization"] == "Bearer synthetic-token"
        payload = json.loads(request.content) if request.content else None
        self.calls.append((request.method, path, payload, request.url.params))
        if path == ITEMS:
            assert request.url.params["status"] == "active"
            return httpx.Response(200, json={"resources": [deepcopy(self.card)]})
        if path == ORDERS:
            rows = deepcopy([self.raw, *self.extra])
            if request.url.params.get("ids"):
                ids = request.url.params.get_list("ids")
                rows = [r for r in rows if r["id"] in ids]
            statuses = request.url.params.get_list("statuses")
            if statuses:
                assert ("dateFrom" in request.url.params) == (statuses == ["in_transit"])
                rows = [r for r in rows if r["status"] in statuses]
            return httpx.Response(200, json={"orders": rows, "hasMore": False})
        if path == TRANSITION:
            self.confirm_count += 1
            assert request.method == "POST" and payload == {"orderId": INTERNAL, "transition": "confirm"}
            if self.denied:
                return httpx.Response(403, json={"error": "PRIVATE ERROR"})
            if self.apply:
                self.ready()
            if self.timeout:
                raise httpx.ReadTimeout("synthetic")
            return httpx.Response(200, json={"success": True})
        if path == LABELS:
            assert payload == {"orderIDs": [POSTING]}
            return httpx.Response(200, json={"taskID": TASK})
        if path == LABELS + "/" + TASK + "/download":
            if self.pdf_pending:
                return httpx.Response(202, json={"status": "processing"})
            if self.pdf_bad:
                return httpx.Response(200, content=b"not PDF")
            pdf = FPDF(unit="mm", format=(100, 150))
            pdf.add_page()
            pdf.set_font("Helvetica", size=10)
            pdf.text(5, 15, "ORIGINAL AVITO " + POSTING)
            return httpx.Response(
                200, content=bytes(pdf.output()), headers={"content-type": "application/pdf"}
            )
        raise AssertionError((request.method, str(request.url)))
