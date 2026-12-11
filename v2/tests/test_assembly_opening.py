"""Fast opening keeps the existing leases, physical scans and write confirmation."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from avito_remote import INTERNAL as AVITO_ORDER
from sqlalchemy import func, select
from test_assembly import call
from test_avito import flow as avito_flow  # noqa: F401
from test_avito import prepare as prepare_avito
from test_instance_data import MUFT, job, state
from test_instance_data import pipeline as pipeline
from test_orders import execute
from test_yandex import pipeline as yandex_pipeline  # noqa: F401
from yandex_remote import ORDER as YANDEX_ORDER

from pack_v2.cli import worker
from pack_v2.infrastructure.jobs import Queue
from pack_v2.infrastructure.models import AuditEvent, Job
from pack_v2.integrations.ozon.instances import GET, POSTING, SET, UPDATE, VALIDATE
from pack_v2.modules.assembly.models import AssemblySession
from pack_v2.modules.instance_data.models import InstanceContext
from pack_v2.modules.orders.models import Shipment


def refresh(pipeline, owner):
    assembly, _, _, _ = pipeline
    request = assembly.open(owner, uuid4(), code=MUFT)
    queued = Queue(assembly.db).claim(lease_seconds=120)
    assert queued.kind == "orders.sync"
    observation = assembly.orders.perform(queued)
    assert observation
    return request["session"], observation


def test_worker_continues_requirements_before_browser_activation(pipeline, owner, identity, db):
    assembly, _, remote, _ = pipeline
    before = len(remote.calls)
    opened = assembly.open(owner, uuid4(), code=MUFT)["session"]
    worker(db, identity, once=True, orders=assembly.orders, orders_minutes=0, assembly=assembly)
    assert [path for path, _, _ in remote.calls[before:]] == [POSTING]
    assert [path for path, _, _ in remote.instance_calls] == [GET]
    with db.transaction() as tx:
        assert tx.scalar(select(InstanceContext.status)) == "ready"
        assert tx.get(AssemblySession, UUID(opened["id"])).status == "opening"
    activated = call(assembly, owner, opened, "activate")
    assert activated["ok"] and activated["session"]["scanned"] == 1
    assert activated["session"]["data"]["pending_unit_id"]
    assert not activated["session"]["data"]["can_verify"]
    repeated = call(assembly, owner, activated["session"], "activate")
    assert repeated["session"]["scanned"] == 1
    assert not any(path in (SET, UPDATE, VALIDATE) for path, _, _ in remote.instance_calls)


@pytest.mark.parametrize("fixture,number", [("yandex_pipeline", YANDEX_ORDER), ("avito_flow", AVITO_ORDER)])
def test_other_marketplaces_keep_their_native_discovery(request, owner, identity, db, fixture, number):
    flow = request.getfixturevalue(fixture)
    assembly, data, remote, account = flow[:4]
    if fixture == "avito_flow":
        prepare_avito(flow, owner)
    opened = assembly.open(owner, uuid4(), code=number)
    assert opened["ok"], opened
    worker(db, identity, once=True, orders=assembly.orders, orders_minutes=0, assembly=assembly)
    with db.transaction() as tx:
        assert tx.scalar(select(InstanceContext.status)) == "ready"
    ready = call(assembly, owner, opened["session"], "activate")
    assert ready["ok"] and ready["session"]["scanned"] == 0, ready


def test_two_continuations_cannot_claim_discovery_twice(pipeline, owner, db):
    assembly, _, remote, _ = pipeline
    opened, observation = refresh(pipeline, owner)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: assembly.continue_opening(observation), range(2)))
    assert sum(results) == 1
    assert [path for path, _, _ in remote.instance_calls] == [GET]
    assert call(assembly, owner, opened, "activate")["session"]["scanned"] == 1
    with db.transaction() as tx:
        assert tx.scalar(select(func.count()).select_from(InstanceContext)) == 1


@pytest.mark.parametrize("change", ["cancel", "expired", "changed", "credentials"])
def test_obsolete_opening_never_reuses_observation(pipeline, owner, db, change):
    assembly, _, remote, account = pipeline
    opened, observation = refresh(pipeline, owner)
    if change == "cancel":
        assert call(assembly, owner, opened, "cancel")["ok"]
    elif change == "expired":
        with db.transaction() as tx:
            tx.get(AssemblySession, UUID(opened["id"])).lease_until = datetime.now(UTC) - timedelta(seconds=1)
    elif change == "changed":
        remote.details_by_number[observation.snapshot.source_id]["products"][0]["quantity"] += 1
        remote.postings[0]["products"][0]["quantity"] += 1
        execute(assembly.orders, owner, account, db)
    else:
        from pack_v2.integrations.models import MarketplaceAccount

        with db.transaction() as tx:
            tx.get(MarketplaceAccount, account).credential_revision += 1
    assert not assembly.continue_opening(observation)
    assert not remote.instance_calls
    assert state(pipeline, owner, opened)["scanned"] == 0


def test_cancelled_session_does_not_warm_a_new_session_with_old_observation(pipeline, owner):
    assembly, _, remote, _ = pipeline
    opened, observation = refresh(pipeline, owner)
    call(assembly, owner, opened, "cancel")
    fresh = assembly.open(owner, uuid4(), code=MUFT)["session"]
    assert fresh["refresh_status"] == "queued"
    assert not assembly.continue_opening(observation)
    assert not remote.instance_calls
    assert state(pipeline, owner, fresh)["scanned"] == 0


def test_browser_can_queue_discovery_before_continuation_without_duplicate(pipeline, owner):
    assembly, _, remote, _ = pipeline
    opened, observation = refresh(pipeline, owner)
    waiting = call(assembly, owner, opened, "activate")
    assert waiting["pending"]
    assert assembly.continue_opening(observation)
    assert call(assembly, owner, waiting["session"], "activate")["session"]["scanned"] == 1
    assert [path for path, _, _ in remote.instance_calls] == [GET]


def test_restart_uses_normal_fresh_discovery_without_cached_response(pipeline, owner):
    assembly, _, remote, _ = pipeline
    opened, _ = refresh(pipeline, owner)
    waiting = call(assembly, owner, opened, "activate")
    job(pipeline)
    assert call(assembly, owner, waiting["session"], "activate")["session"]["scanned"] == 1
    assert [path for path, _, _ in remote.instance_calls] == [POSTING, GET]


def test_foreign_observation_cannot_replace_this_shipments_checks(pipeline, owner):
    assembly, _, remote, _ = pipeline
    opened, observation = refresh(pipeline, owner)
    other = replace(observation, snapshot=replace(observation.snapshot, source_id="other-posting"))
    # Even a caller holding a correct local revision cannot suppress a fresh read
    # with a mismatching provider identity.
    waiting = call(assembly, owner, opened, "activate")
    request = Queue(assembly.db).claim(lease_seconds=120)
    pipeline[1].perform(request, observation=other)
    assert [path for path, _, _ in remote.instance_calls] == [POSTING, GET]
    assert call(assembly, owner, waiting["session"], "activate")["ok"]


def test_denied_discovery_keeps_first_scan_uncommitted(pipeline, owner, db):
    assembly, _, remote, _ = pipeline
    opened, observation = refresh(pipeline, owner)
    remote.instance_mode = "denied"
    assert assembly.continue_opening(observation)
    result = call(assembly, owner, opened, "activate")
    assert not result["ok"] and result["session"]["scanned"] == 0
    assert result["session"]["status"] == "blocked"
    with db.transaction() as tx:
        audit = tx.scalar(select(AuditEvent).where(AuditEvent.kind == "assembly_error"))
        assert audit.details["scanned_code"] == MUFT


def test_retry_after_is_not_bypassed_by_immediate_continuation(pipeline, owner, db):
    assembly, _, remote, _ = pipeline
    opened, observation = refresh(pipeline, owner)
    call(assembly, owner, opened, "activate")
    with db.transaction() as tx:
        context = tx.scalar(select(InstanceContext))
        tx.get(Job, context.job_id).available_at = datetime.now(UTC) + timedelta(minutes=5)
    assert not assembly.continue_opening(observation)
    assert not remote.instance_calls


def test_state_change_during_exemplar_http_never_commits_stale_requirements(pipeline, owner, db):
    assembly, _, remote, _ = pipeline
    opened, observation = refresh(pipeline, owner)

    def cancelled(*_):
        with db.transaction() as tx:
            shipment = tx.get(Shipment, UUID(opened["shipment_id"]))
            shipment.state = "cancelled"
            shipment.assembly_revision += 1

    remote.before_instance = cancelled
    assert assembly.continue_opening(observation)
    result = call(assembly, owner, opened, "activate")
    assert not result["ok"] and result["session"]["scanned"] == 0
    with db.transaction() as tx:
        assert tx.scalar(select(InstanceContext.status)) == "stale"


def test_lost_discovery_lease_cannot_accept_response_or_count_first_scan(pipeline, owner, db):
    assembly, _, remote, _ = pipeline
    opened, observation = refresh(pipeline, owner)

    def lose_lease(*_):
        with db.transaction() as tx:
            context = tx.scalar(select(InstanceContext))
            tx.get(Job, context.job_id).lease_until = datetime.now(UTC) - timedelta(seconds=1)

    remote.before_instance = lose_lease
    assert assembly.continue_opening(observation)
    assert state(pipeline, owner, opened)["scanned"] == 0
    with db.transaction() as tx:
        assert tx.scalar(select(InstanceContext.status)) == "reading"
        assert tx.scalar(select(InstanceContext.encrypted_snapshot)) is None


def test_posting_requirements_survive_reuse_even_when_exemplar_flags_are_false(pipeline, owner, db):
    assembly, _, remote, account = pipeline
    raw = remote.postings[0]
    raw["requirements"] = {
        "products_requiring_gtd": [634662543],
        "products_requiring_mandatory_mark": [634662543],
    }
    remote.make_context(raw, cis=False, gtd=False)
    execute(assembly.orders, owner, account, db)
    opened, observation = refresh(pipeline, owner)
    assert assembly.continue_opening(observation)
    ready = call(assembly, owner, opened, "activate")["session"]
    with db.transaction() as tx:
        requirements = tx.scalar(select(InstanceContext.requirements))["634662543"]
        assert requirements["gtd"] and requirements["cis"] and requirements["cis_market"] == "required"
    assert ready["data"]["pending_unit_id"] and not ready["data"]["can_verify"]
