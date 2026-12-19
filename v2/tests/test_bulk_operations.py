import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from avito_remote import INTERNAL
from sqlalchemy import select
from test_avito import flow as flow
from test_documents import labels as labels
from test_instance_data import pipeline as pipeline
from test_orders import execute
from test_readiness import ready_pipeline as ready_pipeline

from pack_v2.infrastructure.jobs import Queue
from pack_v2.infrastructure.models import Job
from pack_v2.integrations.avito.transport import TRANSITION
from pack_v2.modules.operations.models import Operation
from pack_v2.modules.operations.public import Operations
from pack_v2.shared.errors import Conflict


def service(flow, owner):
    assembly, data, _, account, _ = flow
    execute(assembly.orders.catalog, owner, account, assembly.db)
    execute(assembly.orders, owner, account, assembly.db)
    return Operations(assembly.db, assembly.connections, assembly.orders, data, assembly, assembly.documents)


def run(service):
    with service.db.transaction() as tx:
        for row in tx.scalars(select(Job).where(Job.status == "pending")):
            row.available_at = datetime.now(UTC) - timedelta(seconds=1)
    job = Queue(service.db).claim(120)
    assert job
    if job.kind == "orders.operation":
        service.perform(job)
    elif job.kind == "documents.label":
        service.documents.perform(job)
    else:
        raise AssertionError(job.kind)


def test_bulk_avito_ready_readback_without_fake_physical_completion(flow, owner):
    s = service(flow, owner)
    shipment = s.orders.list_shipments(owner).items[0].id
    command = uuid4()
    requested = s.request(owner, command, "ready", [shipment])
    assert s.request(owner, command, "ready", [shipment]) == requested
    run(s)
    assert flow[2].confirm_count == 1
    run(s)
    result = s.status(owner, [UUID(v) for v in requested["operation_ids"]])
    assert result[0]["status"] == "succeeded", result
    assert flow[2].confirm_count == 1
    assert not s.assembly.queue(owner)[0]["verified"]


def test_unknown_native_bulk_write_is_never_repeated(flow, owner, db):
    s = service(flow, owner)
    shipment = s.orders.list_shipments(owner).items[0].id
    flow[2].timeout, flow[2].apply = True, False
    requested = s.request(owner, uuid4(), "ready", [shipment])
    for _ in range(3):
        run(s)
    assert flow[2].confirm_count == 1
    with pytest.raises(Conflict):
        s.request(owner, uuid4(), "ready", [shipment])
    with db.transaction() as tx:
        row = tx.get(Operation, UUID(requested["operation_ids"][0]))
        assert row.started_at and row.status == "checking"


def test_ozon_bulk_retries_only_proven_ship_failed_and_stops_after_three(ready_pipeline, labels, owner, db):
    assembly, data, remote, account = ready_pipeline
    raw = remote.postings[0]
    raw["products"] = raw["products"][1:]
    raw["products"][0]["quantity"] = 1
    raw["requirements"] = {"products_requiring_gtd": [], "products_requiring_mandatory_mark": []}
    raw["optional"] = {"products_with_possible_mandatory_mark": []}
    remote.make_context(raw, cis=False, gtd=False)
    execute(assembly.orders, owner, account, db)
    shipment = assembly.orders.list_shipments(owner).items[0].id
    remote.ship_mode = "failed"
    s = Operations(db, assembly.connections, assembly.orders, data, assembly, assembly.documents)
    requested = s.request(owner, uuid4(), "ready", [shipment])
    for _ in range(8):
        row = s.status(owner, [UUID(requested["operation_ids"][0])])[0]
        if row["status"] in ("failed", "succeeded", "stale"):
            break
        run(s)
    row = s.status(owner, [UUID(requested["operation_ids"][0])])[0]
    assert row["status"] == "failed", row
    assert len(remote.ship_calls) == 3, row["message"]
    assert not assembly.queue(owner)[0]["verified"]


def test_avito_dispatch_is_explicit_and_confirmed_by_native_readback(flow, owner):
    remote, sent = flow[2], []
    remote.ready()

    def handle(request):
        if request.url.path != TRANSITION:
            return remote.handle(request)
        packet = json.loads(request.content)
        sent.append(packet)
        assert packet == {"orderId": INTERNAL, "transition": "perform"}
        remote.raw.update(status="in_transit", availableActions=[])
        return httpx.Response(200, json={"success": True})

    remote.transport = httpx.MockTransport(handle)
    s = service(flow, owner)
    shipment = s.orders.list_shipments(owner).items[0].id
    result = s.request(owner, uuid4(), "dispatch", [shipment])
    assert not sent
    run(s)
    run(s)
    assert len(sent) == 1
    assert s.status(owner, [UUID(result["operation_ids"][0])])[0]["status"] == "succeeded"


def test_bulk_download_queues_missing_once_and_never_ships(ready_pipeline, labels, owner, db):
    assembly, data, remote, account = ready_pipeline
    service = Operations(db, assembly.connections, assembly.orders, data, assembly, assembly.documents)
    raw = remote.postings[0]
    raw.update(status="awaiting_deliver", substatus="posting_formed")
    execute(assembly.orders, owner, account, db)
    ids = [assembly.orders.list_shipments(owner).items[0].id]
    assert service.label_progress(owner, ids, prepare=True)["pending"] == 0
    assert Queue(db).claim() is None
    from test_orders import posting

    blocked = ids[0]
    raw = posting(
        "777-123-1",
        order_id=777,
        order_number="777-123",
        parent_posting_number=None,
        related_postings={"related_posting_numbers": []},
        status="awaiting_deliver",
        substatus="posting_formed",
        tracking_number="777tracking",
        scanit="ii777",
        barcodes={"upper_barcode": "777-123-1", "lower_barcode": "ii777"},
    )
    remote.postings.append(raw)
    raw["requirements"] = {"products_requiring_gtd": [], "products_requiring_mandatory_mark": []}
    raw["optional"] = {"products_with_possible_mandatory_mark": []}
    remote.make_context(raw, cis=False, gtd=False)
    execute(assembly.orders, owner, account, db)
    ids = [r.id for r in assembly.orders.list_shipments(owner).items if r.id != blocked]
    for _ in range(2):
        assert service.label_progress(owner, ids, prepare=True) == {"ready": 0, "pending": 1, "total": 1}
    for _ in range(4):
        run(service)
        if service.label_progress(owner, ids)["ready"]:
            break
    assert service.label_progress(owner, ids, prepare=True)["ready"] == 1
    assert service.documents.order_pdf(owner, ids).startswith(b"%PDF")
    assert service.label_progress(owner, [blocked, *ids], prepare=True) == {
        "ready": 1,
        "pending": 0,
        "total": 2,
    }
    with pytest.raises(Conflict, match="По некоторым заказам не удалось получить стикеры"):
        service.documents.order_pdf(owner, [blocked, *ids])
    assert len(labels.tasks) == 1 and not remote.ship_calls
    assert Queue(db).claim() is None
