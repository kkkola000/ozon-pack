from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select
from test_assembly import call
from test_yandex_fulfillment import flow as flow
from test_yandex_fulfillment import marked, until
from yandex_remote import ORDER

from pack_v2.infrastructure.jobs import Queue
from pack_v2.modules.marking.models import MarkingAssignment
from pack_v2.modules.reports.public import Reports
from pack_v2.modules.returns.public import Returns


def test_yandex_return_links_native_order_and_releases_captured_code(flow, owner, db, client):
    assembly, data, remote, account, _ = flow
    reports = Reports(db, assembly.connections, assembly, assembly.orders, client.app.state.identity)
    assembly.on_complete = assembly.readiness.on_complete = reports.capture
    old = remote.transport.handle_request

    def http(request):
        assert db.engine.pool.checkedout() == 0
        if request.url.path == "/v2/campaigns":
            return httpx.Response(
                200, json={"campaigns": [{"id": 777, "business": {"id": 123}}], "pager": {"pagesCount": 1}}
            )
        if request.url.path == "/v2/campaigns/777/returns":
            values = (
                []
                if request.url.params.get("shipmentStatuses")
                else [
                    {
                        "id": 7,
                        "orderId": int(ORDER),
                        "shipmentStatus": "PICKED",
                        "updateDate": "2026-11-28T10:00:00Z",
                        "items": [{"shopSku": remote.raw["items"][0]["offerId"], "count": 1}],
                    }
                ]
            )
            return httpx.Response(200, json={"status": "OK", "result": {"returns": values, "paging": {}}})
        return old(request)

    remote.transport = httpx.MockTransport(http)
    view = marked(flow, owner)
    view = call(assembly, owner, view, "complete")["session"]
    view = until(flow, owner, view, lambda state: state["status"] == "ready")
    assert reports.listing(owner)["total"] == 1
    service = Returns(
        db,
        assembly.connections,
        assembly.orders,
        assembly.orders.catalog,
        data.marking,
        data,
        assembly.readiness,
        assembly,
    )
    service.request_sync(owner, account)
    for _ in range(10):
        job = Queue(db).claim(120)
        if job.kind == "returns.sync":
            service.perform(job)
            break
        assert job.kind == "documents.label"
        assembly.documents.perform(job)
    else:
        raise AssertionError("Return job not reached")
    row = service.listing(owner, state="received")["items"][0]
    assert row["linked"] and row["external_id"] == "777:7" and row["posting_number"] == ORDER
    act = service.create_act(owner, uuid4(), account, datetime.now(UTC).date(), [UUID(row["id"])])["act"]
    job = Queue(db).claim(120)
    assert job.kind == "returns.release"
    service.perform(job)
    with db.transaction() as tx:
        assignment = tx.scalar(select(MarkingAssignment))
        assert assignment.release_reason == "return_act"
    assert service.detail(owner, UUID(act["id"]))["releases"][0]["status"] == "applied"
