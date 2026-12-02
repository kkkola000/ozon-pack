import base64
import io
import json

import httpx
import pytest
from fpdf import FPDF
from pypdf import PdfReader
from sqlalchemy import select
from test_orders import execute
from test_yandex import CREDS, SOURCE
from test_yandex_fulfillment import flow as flow
from test_yandex_fulfillment import work
from yandex_remote import ORDER, order

from pack_v2.infrastructure.jobs import Queue
from pack_v2.integrations.ozon.documents import OzonLabelAdapter
from pack_v2.integrations.yandex.documents import YandexLabelAdapter
from pack_v2.modules.documents.models import ShipmentLabel
from pack_v2.shared.archives import zip_files
from pack_v2.shared.errors import DomainError


def pdf():
    document = FPDF()
    document.add_page()
    document.set_font("Helvetica", size=10)
    document.text(10, 20, "ORIGINAL PROVIDER DOCUMENT")
    return bytes(document.output())


def test_yandex_requested_format_and_legacy_shipment_zero_fallback():
    raw, calls = order(), []

    def handle(request):
        calls.append(str(request.url))
        if request.url.path.endswith("/orders"):
            return httpx.Response(200, json={"orders": [raw]})
        assert request.url.params["format"] == "A9_HORIZONTALLY"
        if "/shipments/0/" in request.url.path:
            return httpx.Response(404)
        assert request.url.path == f"/v2/campaigns/777/orders/{ORDER}/delivery/labels"
        return httpx.Response(200, content=pdf())

    with YandexLabelAdapter(SOURCE, CREDS, transport=httpx.MockTransport(handle)) as client:
        task = client.create(ORDER, "A9_HORIZONTALLY")
        ready = client.poll(task, ORDER)
        content = client.download(ready.url)
    assert "ORIGINAL PROVIDER DOCUMENT" in PdfReader(io.BytesIO(content)).pages[0].extract_text()
    assert any("/shipments/0/" in call for call in calls)
    assert any("/delivery/labels?" in call for call in calls)


@pytest.mark.parametrize("encoded", [False, True])
def test_ozon_giveout_pdf_binary_or_base64(encoded):
    from test_ozon_reader import CREDS, SOURCE

    original = pdf()

    def handle(request):
        assert request.method == "POST" and request.url.path == "/v1/return/giveout/get-pdf"
        assert json.loads(request.content) == {}
        return (
            httpx.Response(200, json={"result": {"file_content": base64.b64encode(original).decode()}})
            if encoded
            else httpx.Response(200, content=original)
        )

    with OzonLabelAdapter(SOURCE, CREDS, transport=httpx.MockTransport(handle)) as client:
        assert client.giveout_pdf() == original


def test_zip_rejects_duplicate_names_and_path_traversal():
    with pytest.raises(DomainError):
        zip_files([("../file.pdf", b"data")])
    with pytest.raises(DomainError):
        zip_files([("file.pdf", b"data"), ("file.pdf", b"data")])


def test_background_archive_saves_ready_yandex_label_without_opening_assembly(flow, owner, db):
    assembly, _, remote, account, _ = flow
    remote.unmarked()
    remote.raw["substatus"] = "READY_TO_SHIP"
    execute(assembly.orders.catalog, owner, account, db)
    execute(assembly.orders, owner, account, db)
    assert assembly.current(owner) is None
    assembly.documents.schedule()
    job = Queue(db).claim(120)
    assert job and job.kind == "documents.archive"
    assembly.documents.perform(job)
    for _ in range(4):
        with db.transaction() as tx:
            row = tx.scalar(select(ShipmentLabel))
            if row and row.status == "ready":
                assert row.encrypted_pdf and row.archive_snapshot["box_units"] == []
                break
        work(flow)
    else:
        pytest.fail("Ready Yandex label was not archived")
    assert assembly.current(owner) is None
