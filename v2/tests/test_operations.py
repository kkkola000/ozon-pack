"""Real PostgreSQL operations: staff, return receipts, reports and local marking lifecycle."""

import re
from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
from conftest import PASSWORD, login
from sqlalchemy import func, select
from test_assembly import call
from test_instance_data import pipeline as pipeline
from test_readiness import all_scans, run_ready
from test_readiness import ready_pipeline as ready_pipeline

from pack_v2.infrastructure.jobs import Queue
from pack_v2.infrastructure.models import AuditEvent, Job
from pack_v2.modules.marking.models import MarkingAssignment
from pack_v2.modules.reports.public import Reports, day_of
from pack_v2.modules.returns.models import ReturnAct, ReturnRecord, ReturnRelease, ReturnSync
from pack_v2.modules.returns.public import Returns
from pack_v2.shared.errors import Conflict, Forbidden


def csrf(client, path="/settings"):
    response = client.get(path)
    assert response.status_code == 200, response.text
    return {"x-csrf-token": re.search(r'name="csrf-token" content="([^"]+)"', response.text).group(1)}


def return_raw(number="100", status="ReceivedBySeller", posting="59511155-0034-1"):
    return {
        "id": int(number),
        "posting_number": posting,
        "order_id": 59511155,
        "order_number": "59511155-0034",
        "visual": {
            "status": {"sys_name": status, "display_name": status},
            "change_moment": "2026-11-28T12:00:00Z",
        },
        "logistic": {"barcode": "RETURN-" + number, "final_moment": "2026-11-28T14:00:00Z"},
        "product": {"sku": 634662543, "offer_id": "PF-M02", "name": "Возврат товара", "quantity": 1},
        "place": {"name": "Пункт возвратов"},
        "customer": {"phone": "PRIVATE-NOT-STORED"},
    }


@pytest.fixture
def operations(ready_pipeline, client, owner, db):
    assembly, data, remote, account = ready_pipeline
    reports = Reports(db, assembly.connections, assembly, assembly.orders, client.app.state.identity)
    assembly.on_complete = assembly.readiness.on_complete = reports.capture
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
    for key, value in {
        "assembly": assembly,
        "instance_data": data,
        "orders": assembly.orders,
        "catalog": assembly.orders.catalog,
        "connections": assembly.connections,
        "reports": reports,
        "returns": service,
        "readiness": assembly.readiness,
    }.items():
        setattr(client.app.state, key, value)
    remote.return_rows = [return_raw()]
    original = remote.handle

    def handle(request):
        if request.url.path == "/v1/returns/list":
            assert db.engine.pool.checkedout() == 0
            if remote.return_rows == "denied":
                return httpx.Response(403, json={"message": "PRIVATE-API-KEY"})
            return httpx.Response(200, json={"returns": remote.return_rows, "has_next": False})
        return original(request)

    remote.handle = handle
    return service, reports, ready_pipeline


def sync_returns(operations, owner):
    service = operations[0]
    result = service.request_sync(owner)
    assert result["run_ids"]
    job = Queue(service.db).claim(120)
    assert job and job.kind == "returns.sync", job
    service.perform(job)
    with service.db.transaction() as tx:
        run = tx.get(ReturnSync, UUID(result["run_ids"][0]))
        assert run.status == "succeeded", run.error
    return service.listing(owner, state="all")["items"]


def create_act(operations, owner):
    rows = sync_returns(operations, owner)
    service, _, pipeline = operations
    result = service.create_act(owner, uuid4(), pipeline[3], datetime.now(UTC).date(), [UUID(rows[0]["id"])])
    return result["act"]


def test_staff_edit_revokes_sessions_and_protects_owner(client, owner, db):
    identity = client.app.state.identity
    staff = identity.create_user(owner, "operator", PASSWORD, "packer", frozenset({"pack", "returns"}))
    token = identity.authenticate("operator", PASSWORD, "staff-test", None)
    login(client)
    headers = csrf(client)
    rows = client.get("/api/v2/users").json()
    target = next(row for row in rows if row["id"] == str(staff.id))
    payload = dict(
        revision=target["revision"],
        login="operator",
        role="packer",
        sections=["returns"],
        active=False,
        password="Changed-password-123!",
    )
    assert client.patch("/api/v2/users/" + str(staff.id), json=payload).status_code == 403
    response = client.patch("/api/v2/users/" + str(staff.id), json=payload, headers=headers)
    assert response.status_code == 200, response.text
    assert identity.current(token) is None
    assert client.patch("/api/v2/users/" + str(staff.id), json=payload, headers=headers).status_code == 409
    assert "password_hash" not in repr(rows)
    with db.transaction() as tx:
        assert "Changed-password" not in repr([event.details for event in tx.scalars(select(AuditEvent))])
    admin = identity.create_user(owner, "admin2", PASSWORD, "admin", frozenset())
    with pytest.raises(Forbidden):
        identity.update_user(
            admin, owner.id, 0, login="admin", role="owner", sections=frozenset(), active=False, password=None
        )
    with pytest.raises(Conflict):
        identity.update_user(
            owner, owner.id, 0, login="admin", role="packer", sections=frozenset(), active=True, password=None
        )
    assert client.get("/settings?tab=staff").status_code == 200


def test_return_read_does_not_imply_acceptance_or_release(operations, owner, db, client):
    rows = sync_returns(operations, owner)
    assert len(rows) == 1 and rows[0]["linked"] and rows[0]["state"] == "received"
    assert rows[0]["received_at"] == datetime(2026, 11, 28, 14, tzinfo=UTC)
    with db.transaction() as tx:
        assert tx.scalar(select(func.count()).select_from(ReturnAct)) == 0
        row = tx.scalar(select(ReturnRecord))
        assert "PRIVATE-NOT-STORED" not in repr(row.items)
    login(client)
    for path in (
        "/returns",
        "/returns?state=all",
        "/reports/shipped",
        "/reports/returns",
        "/logs",
        "/settings?tab=staff",
        "/settings?tab=printing",
    ):
        response = client.get(path)
        assert response.status_code == 200, (path, response.text)


def test_no_missing_return_is_declared_received(operations, owner):
    service, _, pipeline = operations
    pipeline[2].return_rows = [return_raw(status="ArrivedAtReturnPlace")]
    sync_returns(operations, owner)
    pipeline[2].return_rows = []
    sync_returns(operations, owner)
    row = service.listing(owner, state="all")["items"][0]
    assert row["state"] == "unknown" and row["received_at"] is None and row["act_id"] is None


def test_act_quantity_scan_idempotence_and_confirmation(operations, owner, db, client):
    service = operations[0]
    act = create_act(operations, owner)
    uid = UUID(act["id"])
    command = uuid4()
    with pytest.raises(Conflict, match="Сначала"):
        service.change(owner, uuid4(), uid, act["revision"], action="scan", code="OZN634662543")
    sticker = service.scan_return(owner, "RETURN-100", act_id=uid)
    unchanged = service.detail(owner, uid)
    assert unchanged["revision"] == act["revision"] and unchanged["lines"][0]["scanned"] == 0
    record_id = UUID(sticker["id"])
    result = service.change(
        owner, command, uid, act["revision"], action="scan", code="OZN634662543", return_id=record_id
    )
    replay = service.change(
        owner, command, uid, act["revision"], action="scan", code="OZN634662543", return_id=record_id
    )
    assert result["act"]["lines"][0]["scanned"] == replay["act"]["lines"][0]["scanned"] == 1
    assert result["act"]["can_confirm"]
    with pytest.raises(Conflict):
        service.change(owner, uuid4(), uid, 0, action="confirm")
    done = service.change(owner, uuid4(), uid, result["act"]["revision"], action="confirm")
    assert done["act"]["confirmed_at"]
    with pytest.raises(Conflict):
        service.change(
            owner,
            uuid4(),
            uid,
            done["act"]["revision"],
            action="mark",
            line_id=UUID(act["lines"][0]["id"]),
            decision="accepted",
        )
    login(client)
    assert client.get("/reports/returns").status_code == 200
    assert client.get("/reports/returns/" + str(uid)).status_code == 200
    assert client.get("/reports/returns/" + str(uid) + "/print").status_code == 200
    with db.transaction() as tx:
        assert tx.scalar(select(func.count()).select_from(ReturnAct)) == 1


def test_duplicate_trip_cannot_claim_return_twice(operations, owner, db):
    rows = sync_returns(operations, owner)
    service, _, pipeline = operations
    command, ids = uuid4(), [UUID(rows[0]["id"])]
    first = service.create_act(owner, command, pipeline[3], datetime.now(UTC).date(), ids)
    assert (
        service.create_act(owner, command, pipeline[3], datetime.now(UTC).date(), ids)["act_id"]
        == first["act_id"]
    )
    with pytest.raises(Conflict):
        service.create_act(owner, uuid4(), pipeline[3], datetime.now(UTC).date(), ids)


def test_only_completed_assemblies_enter_report_and_cutoff_is_frozen(operations, owner, client, db):
    _, reports, pipeline = operations
    view = all_scans(pipeline, owner)
    assert reports.listing(owner)["total"] == 0
    assert call(pipeline[0], owner, view, "complete")["ok"]
    assert reports.listing(owner)["total"] == 0
    run_ready(pipeline)
    run_ready(pipeline)
    rows = reports.listing(owner)
    assert rows["total"] == 1 and len(rows["items"]) == 1
    assert rows["items"][0]["state"] == "awaiting_dispatch"
    assert sum(item["quantity"] for item in rows["items"][0]["items"]) == 3
    assert any(item.get("image_url") for item in rows["items"][0]["items"])
    with db.transaction() as tx:
        session = tx.get(
            __import__("pack_v2.modules.assembly.models", fromlist=["AssemblySession"]).AssemblySession,
            UUID(view["id"]),
        )
        reports.capture(tx, session)
    assert reports.listing(owner)["total"] == 1
    reports.set_cutoff(owner, "00:01", 0)
    assert reports.listing(owner, day=datetime.fromisoformat(rows["day"]).date())["total"] == 1
    assert "59511155-0034-1" in reports.csv(owner, day=datetime.fromisoformat(rows["day"]).date()).decode(
        "utf-8-sig"
    )
    assert day_of(datetime(2026, 11, 29, 14, 59, tzinfo=UTC), "18:00").isoformat() == "2026-11-29"
    assert day_of(datetime(2026, 11, 29, 15, 0, tzinfo=UTC), "18:00").isoformat() == "2026-11-30"


def test_cancelled_window_never_enters_reports(operations, owner):
    _, reports, pipeline = operations
    view = all_scans(pipeline, owner)
    call(pipeline[0], owner, view, "cancel")
    assert reports.listing(owner)["total"] == 0


def test_cancelling_completed_session_keeps_fact_with_cancelled_status(operations, owner):
    _, reports, pipeline = operations
    view = all_scans(pipeline, owner)
    call(pipeline[0], owner, view, "complete")
    run_ready(pipeline)
    run_ready(pipeline)
    view = pipeline[0].session(owner, UUID(view["id"]))
    assert view["status"] == "ready"
    result = call(pipeline[0], owner, view, "cancel")
    assert result["ok"], result
    report = reports.listing(owner)
    assert report["total"] == 1 and report["items"][0]["cancelled"]
    assert "Отменена" in reports.csv(owner).decode("utf-8-sig")


def test_return_act_releases_all_captured_bindings_and_old_act_never_frees_new(operations, owner, db):
    service, _, pipeline = operations
    view = all_scans(pipeline, owner)
    call(pipeline[0], owner, view, "complete")
    run_ready(pipeline)
    run_ready(pipeline)
    with db.transaction() as tx:
        binding = tx.scalar(select(MarkingAssignment).where(MarkingAssignment.released_at.is_(None)))
        original_id = binding.id
        values = {
            key: getattr(binding, key)
            for key in (
                "mark_id",
                "account_id",
                "order_id",
                "shipment_id",
                "unit_id",
                "allocation_id",
                "posting_number",
                "actor_id",
            )
        }
    act = create_act(operations, owner)
    request = Queue(db).claim(120)
    assert request.kind == "returns.release"
    service.perform(request)
    with db.transaction() as tx:
        assert tx.get(MarkingAssignment, original_id).release_reason == "return_act"
        assert tx.scalar(select(ReturnRelease)).status == "applied"
        replacement = MarkingAssignment(id=uuid4(), **values)
        tx.add(replacement)
        tx.flush()
        new_id = replacement.id
        release = tx.scalar(select(ReturnRelease))
        job = tx.get(Job, release.job_id)
        job.status = "pending"
        job.finished_at = None
        release.status = "pending"
    request = Queue(db).claim(120)
    service.perform(request)
    with db.transaction() as tx:
        assert tx.get(MarkingAssignment, new_id).released_at is None
    assert service.detail(owner, UUID(act["id"]))["releases"][0]["status"] == "applied"


def test_return_release_waits_for_active_assembly(operations, owner, db):
    service, _, pipeline = operations
    all_scans(pipeline, owner)
    create_act(operations, owner)
    request = Queue(db).claim(120)
    assert request.kind == "returns.release"
    service.perform(request)
    with db.transaction() as tx:
        assert tx.scalar(select(MarkingAssignment)).released_at is None
        assert tx.get(Job, request.id).status == "pending"
        assert "собирается" in tx.scalar(select(ReturnRelease)).error


def test_conflicting_order_identity_never_links_or_releases(operations, owner, db):
    service, _, pipeline = operations
    pipeline[2].return_rows = [dict(return_raw(), order_id=999999999)]
    rows = sync_returns(operations, owner)
    assert not rows[0]["linked"]
    act = service.create_act(owner, uuid4(), pipeline[3], datetime.now(UTC).date(), [UUID(rows[0]["id"])])[
        "act"
    ]
    assert not act["releases"]


def test_return_api_mutations_require_csrf_and_returns_permission(operations, owner, client):
    records = sync_returns(operations, owner)
    login(client)
    payload = {
        "command_id": str(uuid4()),
        "account_id": str(operations[2][3]),
        "day": datetime.now(UTC).date().isoformat(),
        "return_ids": [records[0]["id"]],
    }
    assert client.post("/api/v2/returns/acts", json=payload).status_code == 403
    response = client.post("/api/v2/returns/acts", json=payload, headers=csrf(client, "/returns"))
    assert response.status_code == 201, response.text
    act = response.json()["act"]
    assert client.get("/api/v2/returns/commands/" + payload["command_id"]).status_code == 200
    result = client.post(
        "/api/v2/returns/acts/" + act["id"],
        headers=csrf(client, "/returns"),
        json={
            "command_id": str(uuid4()),
            "revision": 0,
            "action": "mark",
            "line_id": act["lines"][0]["id"],
            "decision": "rejected",
            "note": "",
        },
    )
    assert result.status_code == 400
    operator = client.app.state.identity.create_user(
        owner, "no-returns", PASSWORD, "packer", frozenset({"pack"})
    )
    with pytest.raises(Forbidden):
        operations[0].listing(operator)
    with pytest.raises(Forbidden):
        operations[0].command_result(operator, UUID(payload["command_id"]))


def test_reports_backfill_is_idempotent_for_existing_v2_completions(operations, owner, db):
    _, reports, pipeline = operations
    pipeline[0].on_complete = pipeline[0].readiness.on_complete = None
    view = all_scans(pipeline, owner)
    call(pipeline[0], owner, view, "complete")
    run_ready(pipeline)
    run_ready(pipeline)
    assert reports.listing(owner)["total"] == 0
    reports.schedule()
    job = Queue(db).claim(120)
    assert job.kind == "reports.backfill"
    reports.perform(job)
    assert reports.listing(owner)["total"] == 1
    with db.transaction() as tx:
        job = tx.get(Job, job.id)
        job.status = "pending"
        job.finished_at = None
    job = Queue(db).claim(120)
    reports.perform(job)
    assert reports.listing(owner)["total"] == 1


def test_confirmed_act_history_paginates_and_allows_empty_date(operations, owner, db, client):
    service, _, pipeline = operations
    now = datetime.now(UTC)
    with db.transaction() as tx:
        for sequence in range(1, 56):
            tx.add(
                ReturnAct(
                    account_id=pipeline[3],
                    received_day=now.date(),
                    sequence=sequence,
                    created_by=owner.id,
                    confirmed_by=owner.id,
                    confirmed_at=now,
                )
            )
    first = service.act_history(owner, page=1)
    second = service.act_history(owner, page=2)
    assert first["total"] == second["total"] == 55
    assert len(first["items"]) == 50 and len(second["items"]) == 5
    login(client)
    assert client.get("/reports/returns?day=").status_code == 200
    assert client.get("/reports/shipped?day=").status_code == 200
    old = client.get("/reports?day=&page=2")
    assert old.status_code == 307 and old.headers["location"] == "/reports/shipped?day=&page=2"
