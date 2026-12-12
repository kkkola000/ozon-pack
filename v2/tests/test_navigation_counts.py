"""Navigation uses global local counts, section rights and the assembly completion proof."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from conftest import PASSWORD, login
from pydantic import SecretStr
from sqlalchemy import select
from test_assembly import call
from test_instance_data import pipeline as pipeline  # noqa: F401
from test_operations import operations as operations  # noqa: F401
from test_operations import return_raw, sync_returns
from test_orders import execute
from test_readiness import all_scans, run_ready
from test_readiness import ready_pipeline as ready_pipeline  # noqa: F401

from pack_v2.infrastructure.models import Job
from pack_v2.modules.assembly.models import AssemblySession
from pack_v2.modules.orders.models import Shipment
from pack_v2.modules.returns.models import ReturnRecord
from pack_v2.web.navigation import Navigation


@pytest.fixture
def navigation(operations, client):
    service, _, (assembly, _, _, _) = operations
    navigation = Navigation(assembly, assembly.orders, service)
    client.app.state.navigation = navigation
    return navigation


def pickups(operations, owner, count=1):
    remote = operations[2][2]
    remote.return_rows = [return_raw(str(1000 + n), status="ArrivedAtReturnPlace") for n in range(count)]
    return sync_returns(operations, owner)


def expected_counts(pack, assembly, dispatch, returns):
    return {
        "pack": pack,
        "orders": assembly + dispatch,
        "orders_awaiting_assembly": assembly,
        "orders_awaiting_dispatch": dispatch,
        "returns": returns,
    }


def test_zero_counts_and_authentication(client, owner):
    assert client.get("/api/v2/navigation/counts").status_code == 401
    login(client)
    response = client.get("/api/v2/navigation/counts")
    assert response.status_code == 200
    assert response.json() == expected_counts(0, 0, 0, 0)
    assert "no-store" in response.headers["cache-control"]


def test_global_counts_ignore_current_filters_and_do_not_load_workspaces(
    navigation, operations, owner, db, client, monkeypatch
):
    assembly = operations[2][0]
    orders, connections = assembly.orders, assembly.connections
    second = connections.create(owner, "Второй кабинет", "987", SecretStr("test-key"))
    execute(orders, owner, second, db)
    with db.transaction() as tx:
        tx.scalar(select(Shipment).where(Shipment.account_id == second)).state = "awaiting_dispatch"
    pickups(operations, owner)
    before_calls = len(operations[2][2].calls)
    with db.transaction() as tx:
        jobs = list(tx.scalars(select(Job.id)))

    def heavy(*args, **kwargs):
        raise AssertionError("Navigation must not load products, entire order lists or act previews")

    monkeypatch.setattr(orders, "packing_board", heavy)
    monkeypatch.setattr(orders, "list_shipments", heavy)
    monkeypatch.setattr(navigation.returns, "listing", heavy)
    login(client)
    response = client.get(f"/api/v2/navigation/counts?account_id={second}&q=missing&since=2000-01-01")
    assert response.json() == expected_counts(2, 1, 1, 1)
    assert len(operations[2][2].calls) == before_calls
    with db.transaction() as tx:
        assert list(tx.scalars(select(Job.id))) == jobs


@pytest.mark.parametrize(
    "sections", [frozenset(), frozenset({"pack"}), frozenset({"orders"}), frozenset({"returns"})]
)
def test_only_permitted_sections_are_counted(navigation, owner, identity, client, sections, monkeypatch):
    identity.create_user(owner, "menu-reader", PASSWORD, "packer", sections)

    def denied(*args, **kwargs):
        raise AssertionError("A hidden section must not be read")

    if "pack" not in sections:
        monkeypatch.setattr(navigation.assembly, "queue_count", denied)
    if "orders" not in sections:
        monkeypatch.setattr(navigation.orders, "shipment_counts", denied)
    if "returns" not in sections:
        monkeypatch.setattr(navigation.returns, "pickup_count", denied)
    login(client, "menu-reader")
    response = client.get("/api/v2/navigation/counts")
    keys = set(sections)
    if "orders" in sections:
        keys.update(("orders_awaiting_assembly", "orders_awaiting_dispatch"))
    assert response.status_code == 200 and set(response.json()) == keys


def test_completed_assembly_leaves_pack_count_but_stays_in_market_waiting_orders(
    navigation, operations, owner, db
):
    pipeline = operations[2]
    assembly = pipeline[0]
    view = all_scans(pipeline, owner)
    call(assembly, owner, view, "complete")
    assert navigation.counts(owner)["pack"] == 1
    run_ready(pipeline)
    run_ready(pipeline)
    assert navigation.counts(owner) == expected_counts(0, 0, 1, 0)
    with db.transaction() as tx:
        session = tx.get(AssemblySession, UUID(view["id"]))
        session.finished_at = datetime.now(UTC) - timedelta(days=3)
        shipment = tx.get(Shipment, session.shipment_id)
        shipment.revision += 1
    assert assembly.queue_count(owner) == assembly.board(owner)["all_count"] == 0
    with db.transaction() as tx:
        tx.get(Shipment, UUID(view["shipment_id"])).assembly_revision += 1
    assert assembly.queue_count(owner) == assembly.board(owner)["all_count"] == 1


def test_active_cancelled_and_changed_cabinet_counts_match_the_assembly_board(navigation, operations, owner):
    from test_instance_data import open_window

    pipeline = operations[2]
    assembly = pipeline[0]
    view = open_window(pipeline, owner)
    assert assembly.queue_count(owner) == assembly.board(owner)["all_count"] == 1
    call(assembly, owner, view, "cancel")
    assert assembly.queue_count(owner) == 1
    label = assembly.connections.account_labels(owner, section="pack")[0]
    assembly.connections.set_active(owner, label.id, 0, False)
    assert assembly.queue_count(owner) == assembly.board(owner)["all_count"] == 0
    assert navigation.counts(owner)["orders"] == 1


def test_pickup_count_includes_all_pages_but_not_other_return_states(navigation, operations, owner, db):
    records = pickups(operations, owner, 55)
    assert navigation.returns.listing(owner)["pages"] == 2
    assert navigation.counts(owner)["returns"] == 55
    with db.transaction() as tx:
        tx.get(ReturnRecord, UUID(records[0]["id"])).state = "received"
        tx.get(ReturnRecord, UUID(records[1]["id"])).state = "transit"
        tx.get(ReturnRecord, UUID(records[2]["id"])).state = "unknown"
    assert navigation.counts(owner)["returns"] == 52
    assert sum(navigation.returns.workspace_counts(owner)["pickup"].values()) == 52


def test_unready_shipments_are_not_added_to_pack_and_nonwaiting_states_are_not_added_to_orders(
    navigation, operations, owner, db
):
    with db.transaction() as tx:
        shipment = tx.scalar(select(Shipment))
        shipment.transition_failed = True
    assert navigation.counts(owner) == expected_counts(0, 1, 0, 0)
    with db.transaction() as tx:
        tx.scalar(select(Shipment)).state = "delivered"
    assert navigation.counts(owner) == expected_counts(0, 0, 0, 0)
