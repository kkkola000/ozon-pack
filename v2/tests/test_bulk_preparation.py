"""Native bulk packaging preserves real units and never records physical completion."""

from copy import deepcopy
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from sqlalchemy import func, select
from test_assembly import call
from test_avito import flow as _avito_flow
from test_bulk_operations import run
from test_documents import labels as labels
from test_instance_data import pipeline as pipeline
from test_orders import execute
from test_readiness import all_scans
from test_readiness import ready_pipeline as ready_pipeline
from test_splitting import split_pipeline as split_pipeline
from test_yandex_fulfillment import flow as _yandex_flow

from pack_v2.cli import migration_config
from pack_v2.modules.assembly.models import AssemblySession
from pack_v2.modules.documents.models import ShipmentLabel
from pack_v2.modules.operations.public import Operations
from pack_v2.modules.orders.models import OrderUnit, Shipment, ShipmentUnit
from pack_v2.shared.errors import Conflict

avito_flow, yandex_flow = _avito_flow, _yandex_flow


def operations(flow):
    assembly, data = flow[:2]
    return Operations(assembly.db, assembly.connections, assembly.orders, data, assembly, assembly.documents)


def plain_ozon(flow, owner):
    assembly, _, remote, account = flow
    raw = remote.postings[0]
    raw["requirements"] = {"products_requiring_gtd": [], "products_requiring_mandatory_mark": []}
    raw["optional"] = {"products_with_possible_mandatory_mark": []}
    for p in raw["products"]:
        p.pop("mandatory_mark", None)
    remote.make_context(raw, cis=False, gtd=False)
    execute(assembly.orders, owner, account, assembly.db)
    return assembly.orders.list_shipments(owner).items[0].id


def request(s, owner, shipment):
    response = s.request(owner, uuid4(), "ready", [shipment])
    return UUID(response["operation_ids"][0])


def result(s, owner, oid):
    return s.status(owner, [oid])[0]


@pytest.mark.parametrize("mode", ["ok", "timeout_applied", "malformed_applied"])
@pytest.mark.parametrize("keep_root", [False, True])
def test_ozon_bulk_splits_each_unit_and_recovers_lost_ack(split_pipeline, labels, owner, db, mode, keep_root):
    shipment = plain_ozon(split_pipeline, owner)
    s, remote = operations(split_pipeline), split_pipeline[2]
    remote.split_mode, remote.keep_root = mode, keep_root
    oid = request(s, owner, shipment)
    run(s)
    assert result(s, owner, oid)["status"] == "checking", result(s, owner, oid)
    assert len(remote.split_calls) == 1
    assert len(remote.split_calls[0]["packages"]) == 3  # Two equal units are separate packages too.
    assert all(p["products"][0]["quantity"] == 1 for p in remote.split_calls[0]["packages"])
    run(s)
    assert result(s, owner, oid)["status"] == "succeeded", result(s, owner, oid)
    with db.transaction() as tx:
        root = tx.get(Shipment, shipment)
        assert root.state == ("awaiting_dispatch" if keep_root else "split")
        assert (
            tx.scalar(
                select(func.count()).select_from(ShipmentUnit).where(ShipmentUnit.released_at.is_(None))
            )
            == 3
        )
        assert tx.scalar(select(func.count()).select_from(OrderUnit)) == 3
        assert tx.scalar(select(func.count()).select_from(AssemblySession)) == 0
        assert tx.scalar(select(ShipmentLabel)) is None
    assert len(remote.split_calls) == 1
    assert all(not row["verified"] for row in s.assembly.queue(owner))


@pytest.mark.parametrize("mode", ["timeout", "pending"])
def test_unconfirmed_split_is_not_resent(split_pipeline, labels, owner, mode):
    shipment = plain_ozon(split_pipeline, owner)
    s, remote = operations(split_pipeline), split_pipeline[2]
    remote.split_mode = mode
    oid = request(s, owner, shipment)
    for _ in range(3):
        run(s)
    assert result(s, owner, oid)["status"] == "checking", result(s, owner, oid)
    assert len(remote.split_calls) == 1
    with pytest.raises(Conflict):
        request(s, owner, shipment)


@pytest.mark.parametrize("field", ["cis", "gtd", "weight"])
def test_new_ozon_requirements_block_native_mutation(split_pipeline, labels, owner, field):
    shipment = plain_ozon(split_pipeline, owner)
    s, remote = operations(split_pipeline), split_pipeline[2]
    oid = request(s, owner, shipment)
    product = remote.contexts[remote.postings[0]["posting_number"]]["products"][0]
    product[
        {"cis": "is_mandatory_mark_possible", "gtd": "is_gtd_needed", "weight": "is_weight_needed"}[field]
    ] = True
    run(s)
    assert result(s, owner, oid)["status"] == "failed"
    assert "дополнительных данных" in result(s, owner, oid)["message"]
    assert not remote.split_calls


def prepare_yandex(flow, owner, *, same=False):
    assembly, _, remote, account, _ = flow
    if same:
        remote.unmarked()
        remote.raw["items"][0]["count"] = 2
        remote.raw["delivery"]["boxesLayout"][0]["items"][0]["fullCount"] = 2
    else:
        remote.second()
    execute(assembly.orders.catalog, owner, account, assembly.db)
    execute(assembly.orders, owner, account, assembly.db)
    return assembly.orders.list_shipments(owner).items[0].id


@pytest.mark.parametrize("same", [False, True])
@pytest.mark.parametrize("lost_ack", [False, True])
def test_yandex_boxes_confirmed_before_ready_and_not_resent(yandex_flow, owner, db, same, lost_ack):
    shipment = prepare_yandex(yandex_flow, owner, same=same)
    s, remote = operations(yandex_flow), yandex_flow[2]
    old = remote.handle

    def handle(req):
        response = old(req)
        if lost_ack and req.method == "PUT" and req.url.path.endswith("/boxes"):
            raise httpx.ReadTimeout("synthetic lost box acknowledgement", request=req)
        return response

    remote.transport = httpx.MockTransport(handle)
    oid = request(s, owner, shipment)
    run(s)
    assert remote.raw["substatus"] == "STARTED"
    assert len(remote.raw["delivery"]["boxesLayout"]) == 2
    run(s)
    assert remote.raw["substatus"] == "READY_TO_SHIP", result(s, owner, oid)
    run(s)
    assert result(s, owner, oid)["status"] == "succeeded", result(s, owner, oid)
    assert len([c for c in remote.calls if c[0] == "PUT" and c[1].endswith("/boxes")]) == 1
    assert len([c for c in remote.calls if c[0] == "PUT" and c[1].endswith("/status")]) == 1
    with db.transaction() as tx:
        assert tx.scalar(select(func.count()).select_from(AssemblySession)) == 0


def test_yandex_new_requirement_before_box_write_keeps_started(yandex_flow, owner):
    shipment = prepare_yandex(yandex_flow, owner)
    s, remote = operations(yandex_flow), yandex_flow[2]
    oid = request(s, owner, shipment)
    remote.raw["items"][0]["requiredInstanceTypes"] = ["GTD"]
    before = deepcopy(remote.raw["delivery"]["boxesLayout"])
    run(s)
    assert result(s, owner, oid)["status"] == "failed"
    assert remote.raw["substatus"] == "STARTED"
    assert remote.raw["delivery"]["boxesLayout"] == before


def test_already_ready_yandex_does_not_repack(yandex_flow, owner):
    shipment = prepare_yandex(yandex_flow, owner)
    s, remote = operations(yandex_flow), yandex_flow[2]
    remote.raw["substatus"] = "READY_TO_SHIP"
    before = deepcopy(remote.raw["delivery"]["boxesLayout"])
    oid = request(s, owner, shipment)
    run(s)
    assert result(s, owner, oid)["status"] == "succeeded"
    assert remote.raw["delivery"]["boxesLayout"] == before
    assert not [c for c in remote.calls if c[0] == "PUT"]


def test_ozon_bulk_with_completed_supplemental_data_stays_in_assembly(ready_pipeline, labels, owner):
    view = all_scans(ready_pipeline, owner)
    assert call(ready_pipeline[0], owner, view, "cancel")["ok"]
    s = operations(ready_pipeline)
    oid = request(s, owner, UUID(view["shipment_id"]))
    run(s)
    assert result(s, owner, oid)["status"] == "failed"
    assert not ready_pipeline[2].ship_calls


@pytest.mark.parametrize("change", ["requirements", "order"])
def test_changed_ozon_child_cannot_move_allocations(split_pipeline, labels, owner, db, change):
    shipment = plain_ozon(split_pipeline, owner)
    s, remote = operations(split_pipeline), split_pipeline[2]
    oid = request(s, owner, shipment)
    run(s)
    child = remote.split_children[0]
    if change == "requirements":
        remote.contexts[child]["products"][0]["is_gtd_needed"] = True
    else:
        remote.details_by_number[child]["order_id"] += 1
    run(s)
    assert result(s, owner, oid)["status"] == "uncertain"
    with db.transaction() as tx:
        assert (
            tx.scalar(
                select(func.count())
                .select_from(ShipmentUnit)
                .where(ShipmentUnit.shipment_id == shipment, ShipmentUnit.released_at.is_(None))
            )
            == 3
        )
    assert len(remote.split_calls) == 1


def test_retained_root_changed_by_sync_can_still_be_reconciled(split_pipeline, labels, owner):
    shipment = plain_ozon(split_pipeline, owner)
    s, remote = operations(split_pipeline), split_pipeline[2]
    remote.keep_root = True
    oid = request(s, owner, shipment)
    run(s)
    with s.db.transaction() as tx:
        label = s.connections.account_label(tx, split_pipeline[3])
        source = s.connections.source_at_revision(tx, split_pipeline[3], label.credential_revision)
    with s.connections.reader_for_sync(source) as reader:
        observed = reader.get_shipment(remote.postings[0]["posting_number"])
    with s.db.transaction() as tx:
        s.orders.packing_observe(tx, source, observed)
    run(s)
    assert result(s, owner, oid)["status"] == "succeeded", result(s, owner, oid)
    assert len(remote.split_calls) == 1


def test_pending_split_history_cannot_be_lost_by_downgrade(split_pipeline, labels, owner, settings):
    shipment = plain_ozon(split_pipeline, owner)
    s = operations(split_pipeline)
    request(s, owner, shipment)
    run(s)
    with pytest.raises(RuntimeError, match="Native preparation history exists"):
        command.downgrade(migration_config(settings), "0026_assembly_refresh")


def test_pending_native_split_blocks_physical_open_until_confirmed(split_pipeline, labels, owner):
    shipment = plain_ozon(split_pipeline, owner)
    s = operations(split_pipeline)
    oid = request(s, owner, shipment)
    opened = s.assembly.open(owner, uuid4(), shipment_id=shipment)
    assert not opened["ok"] and "Дождитесь результата" in opened["message"]
    run(s)
    run(s)
    assert result(s, owner, oid)["status"] == "succeeded"
    assert s.assembly.open(owner, uuid4(), code="ii-child-0")["ok"]


def test_ambiguous_yandex_boxes_without_application_are_never_resent(yandex_flow, owner):
    shipment = prepare_yandex(yandex_flow, owner)
    s, remote = operations(yandex_flow), yandex_flow[2]
    old, sent = remote.handle, []

    def handle(req):
        if req.method == "PUT" and req.url.path.endswith("/boxes"):
            sent.append(req)
            raise httpx.ReadTimeout("synthetic unapplied box timeout", request=req)
        return old(req)

    remote.transport = httpx.MockTransport(handle)
    oid = request(s, owner, shipment)
    for _ in range(3):
        run(s)
    assert result(s, owner, oid)["status"] == "checking"
    assert len(sent) == 1
    assert remote.raw["substatus"] == "STARTED"


def test_avito_multiple_units_are_not_silently_confirmed(avito_flow, owner):
    from test_bulk_operations import service

    avito_flow[2].raw["items"][0]["count"] = 2
    s = service(avito_flow, owner)
    shipment = s.orders.list_shipments(owner).items[0].id
    oid = request(s, owner, shipment)
    run(s)
    assert result(s, owner, oid)["status"] == "failed"
    assert "не поддерживает разделение" in result(s, owner, oid)["message"]
    assert avito_flow[2].confirm_count == 0


def test_yandex_external_ready_does_not_confirm_unsaved_boxes(yandex_flow, owner):
    shipment = prepare_yandex(yandex_flow, owner)
    s, remote = operations(yandex_flow), yandex_flow[2]
    old = remote.handle

    def handle(req):
        if req.method == "PUT" and req.url.path.endswith("/boxes"):
            raise httpx.ReadTimeout("synthetic unapplied box timeout", request=req)
        return old(req)

    remote.transport = httpx.MockTransport(handle)
    oid = request(s, owner, shipment)
    run(s)
    remote.raw["substatus"] = "READY_TO_SHIP"  # An external actor changed status, not the boxes.
    run(s)
    assert result(s, owner, oid)["status"] == "uncertain"
    assert "не подтвердил" in result(s, owner, oid)["message"]
    assert len(remote.raw["delivery"]["boxesLayout"]) == 1
    assert not [c for c in remote.calls if c[0] == "PUT"]


def test_too_many_yandex_packages_leave_order_unchanged(yandex_flow, owner):
    shipment = prepare_yandex(yandex_flow, owner, same=True)
    s, remote = operations(yandex_flow), yandex_flow[2]
    remote.raw["items"][0]["count"] = 101
    remote.raw["delivery"]["boxesLayout"][0]["items"][0]["fullCount"] = 101
    execute(s.orders, owner, yandex_flow[3], s.db)
    oid = request(s, owner, shipment)
    run(s)
    assert result(s, owner, oid)["status"] == "failed"
    assert "до ста" in result(s, owner, oid)["message"]
    assert remote.raw["substatus"] == "STARTED"
    assert not [c for c in remote.calls if c[0] == "PUT"]
