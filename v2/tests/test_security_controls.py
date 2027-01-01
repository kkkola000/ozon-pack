"""Local fixtures only. No live marketplace and no production credentials."""

import importlib.util
import json
import secrets
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from conftest import PASSWORD, login
from cryptography.fernet import Fernet, InvalidToken
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import SecretStr, ValidationError
from sqlalchemy import LargeBinary, select, text
from test_instance_data import pipeline as pipeline
from test_native_database import native_admin as native_admin
from test_operations import operations as operations
from test_operations import sync_returns
from test_orders import KEY, execute
from test_orders import setup_orders as setup_orders
from test_readiness import ready_pipeline as ready_pipeline

from pack_v2.bootstrap.app import SCHEMA_REVISION, create_app
from pack_v2.bootstrap.models import load_models
from pack_v2.cli import migration_config
from pack_v2.infrastructure.config import Settings
from pack_v2.infrastructure.crypto import PURPOSES, SecretBox
from pack_v2.infrastructure.database import Base
from pack_v2.infrastructure.recovery import ENCRYPTED, _restore_test, consume_receipt
from pack_v2.modules.identity.public import SECTION_LABELS, SECTIONS
from pack_v2.modules.orders.models import Shipment
from pack_v2.shared.errors import DomainError, Forbidden, NotFound
from pack_v2.web.deps import COOKIE


def load_deploy(name):
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).resolve().parents[1] / "deploy" / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_transition_preserves_pending_updates_and_recovery_lock(tmp_path):
    check = load_deploy("provision_access").preflight_state
    check(tmp_path)
    state = tmp_path / "update/status.json"
    state.parent.mkdir()
    for status in ("queued", "running", "failed"):
        data = {"protocol": 1, "status": status, "safe_to_resume": status != "failed"}
        state.write_text(json.dumps(data))
        with pytest.raises(SystemExit):
            check(tmp_path)
        assert json.loads(state.read_text()) == data
    state.write_text(json.dumps({"protocol": 1, "status": "succeeded", "maintenance": False}))
    check(tmp_path)


def test_admin_cannot_self_grant_mark_permissions(owner, identity):
    admin = identity.create_user(owner, "manager", PASSWORD, "admin", frozenset({"stickers"}))
    for right in ("mark_reveal", "mark_reprint"):
        rights = admin.sections | {right}
        with pytest.raises(Forbidden):
            identity.create_user(admin, "staff-extra", PASSWORD, "packer", rights)
        with pytest.raises(Forbidden):
            identity.update_user(
                admin,
                admin.id,
                0,
                login=admin.login,
                role="admin",
                sections=rights,
                active=True,
                password=None,
            )
    scoped = identity.create_user(owner, "manager-limited", PASSWORD, "admin", admin.sections, [])
    assert not scoped.can("settings")
    with pytest.raises(Forbidden):
        identity.list_users(scoped)


def test_staff_limits_and_sessions(client, owner, identity):
    login(client)
    csrf = {"x-csrf-token": client.get("/api/v2/me").json()["csrf"]}
    rights = list(client.get("/settings?tab=staff").context["sections"])
    assert rights == list(SECTION_LABELS) and len(rights) == len(SECTIONS) >= 9
    base = "/api/v2/users"
    for length in (7, 8, 9, len(rights)):
        payload = {
            "login": f"employee{length}",
            "password": PASSWORD,
            "sections": rights[:length],
            "account_ids": None,
            "warehouse_ids": None,
        }
        created = client.post(base, headers=csrf, json=payload)
        assert created.status_code == 201 and set(created.json()["sections"]) == set(rights[:length])
    url = base + "/" + created.json()["id"]
    edit = {"login": payload["login"], "role": "packer", "sections": rights, "revision": 0, "active": False}
    for values in (["pack", "pack"], ["unknown"], rights + ["pack"]):
        for method, path, body in ((client.post, base, payload), (client.patch, url, edit)):
            assert method(path, headers=csrf, json={**body, "sections": values}).status_code in (400, 422)
    with TestClient(client.app) as worker:
        login(worker, payload["login"])
        token = worker.cookies.get(COOKIE)
        mobile = worker.post(
            "/api/v2/mobile/login", json={"login": payload["login"], "password": PASSWORD}
        ).json()["session_token"]
        assert identity.current(token) and identity.current(mobile)
        assert client.patch(url, headers=csrf, json=edit).status_code == 200
        assert worker.get("/api/v2/me").status_code == 401
        worker.cookies.clear()
        worker.cookies.set(COOKIE, mobile)
        assert worker.get("/api/v2/mobile/bootstrap").status_code == 401
    owner_url = base + "/" + str(owner.id)
    edit.update(login="admin", role="owner")
    assert client.patch(owner_url, headers=csrf, json=edit).status_code == 409
    edit.update(active=True, password=PASSWORD + "!")
    assert client.patch(owner_url, headers=csrf, json=edit).status_code == 200
    assert client.get("/api/v2/me").status_code == 401
    login(client, password=PASSWORD + "!")
    assert client.get("/api/v2/me").status_code == 200


def test_recovery_checks_every_encrypted_column_once():
    load_models()
    binary = {
        f"{table.name}.{col.name}"
        for table in Base.metadata.tables.values()
        for col in table.columns
        if isinstance(col.type, LargeBinary)
    }
    configured = [field for fields in ENCRYPTED.values() for field in fields]
    assert set(ENCRYPTED) == set(PURPOSES)
    # In-flight XML fragments are plain input, not a SecretBox payload.
    plain = {"commerce_blocks.data"}
    assert set(configured).isdisjoint(plain)
    assert set(configured) | plain == binary
    assert len(configured) == len(set(configured))


def test_keyring_legacy_rotation_and_isolation(settings, tmp_path):
    path = tmp_path / "keys"
    generate = load_deploy("create_keyring").create_keyring
    generate(path)
    with pytest.raises(FileExistsError):
        generate(path)
    legacy = SecretBox(settings.encryption_key.get_secret_value()).seal(b"old")

    def config():
        return Settings(**{**settings.model_dump(), "keyring_file": path})

    boxes = {key: SecretBox.for_purpose(config(), key) for key in PURPOSES}
    original = boxes["orders"].seal(b"original")
    for purpose, box in boxes.items():
        assert box.open(legacy) == b"old"
        if purpose != "orders":
            with pytest.raises(InvalidToken):
                box.open(original)
    data = json.loads(path.read_text())
    data["orders"].insert(0, Fernet.generate_key().decode())
    path.write_text(json.dumps(data))
    rotated = SecretBox.for_purpose(config(), "orders")
    assert rotated.open(original) == b"original"
    with pytest.raises(InvalidToken):
        boxes["orders"].open(rotated.seal(b"new"))
    data["marking"] = data["orders"]
    path.write_text(json.dumps(data))
    with pytest.raises(ValidationError):
        config()


@pytest.fixture
def limited_role(native_admin, settings, db):
    admin, url = native_admin
    name = "staff_" + uuid4().hex[:12]
    pw = secrets.token_urlsafe(32)
    admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(name), sql.Literal(pw)))
    try:
        admin.execute(load_deploy("provision_access").grants(url.username, name, url.database))
        restricted = url.set(drivername="postgresql+psycopg", username=name, password=pw)
        yield settings.model_copy(
            update={"database_url": SecretStr(restricted.render_as_string(hide_password=False))}
        )
    finally:
        admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(name)))
        admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))


def test_account_policy_isolation_and_scope_change(setup_orders, owner, identity, db, limited_role):
    orders, _, connections, allowed, _ = setup_orders
    other = connections.create(owner, "SECOND", "999999", SecretStr(KEY))
    for aid in [allowed, other]:
        execute(orders, owner, aid, db)
    with db.transaction() as tx:
        ids = dict(tx.execute(select(Shipment.account_id, Shipment.id)).all())
    employee = identity.create_user(
        owner,
        "limited",
        PASSWORD,
        "packer",
        frozenset({"pack", "orders", "returns", "products", "reports", "stickers"}),
        [allowed],
    )
    with TestClient(create_app(limited_role), follow_redirects=False) as c:
        login(c, "limited")
        bootstrap = c.get("/api/v2/mobile/bootstrap").json()
        assert [a["id"] for a in bootstrap["accounts"]["pack"]] == [str(allowed)]
        assert c.get(f"/api/v2/orders/{ids[allowed]}").status_code == 200
        assert c.get(f"/api/v2/orders/{ids[other]}").status_code in (403, 404)
        assert "SECOND" not in c.get("/orders").text
        assert "SECOND" not in c.get("/products").text
        assert c.get("/api/v2/navigation/counts").json()["orders"] == 1
        with pytest.raises(NotFound):
            c.app.state.orders.shipment(employee, ids[other])
        with pytest.raises(Forbidden):
            c.app.state.orders.request_sync(employee, other)
        with c.app.state.db.transaction(employee) as tx:
            assert set(tx.scalars(select(Shipment.id))) == {ids[allowed]}
            assert not tx.scalar(
                text(
                    "SELECT has_schema_privilege('pack_v2','CREATE') OR has_table_privilege('pack_v2.alembic_version','UPDATE')"
                )
            )
        with c.app.state.db.transaction() as tx:
            assert set(tx.scalars(select(Shipment.id))) == set(ids.values())
        identity.update_user(
            owner,
            employee.id,
            0,
            login="limited",
            role="packer",
            sections=employee.sections,
            account_ids=[],
            active=True,
            password=None,
        )
        assert c.get("/api/v2/me").status_code == 401
        login(c, "limited")
        assert c.get("/api/v2/mobile/bootstrap").json()["accounts"]["pack"] == []
        assert c.get("/api/v2/navigation/counts").json()["orders"] == 0
        c.cookies.clear()
        login(c)
        assert c.get("/api/v2/navigation/counts").json()["orders"] == 2


@pytest.mark.skipif(
    not (shutil.which("pg_dump") and shutil.which("pg_restore")), reason="PostgreSQL tools required"
)
def test_actual_restore_and_wrong_key_stop(native_admin, settings, tmp_path):
    admin, url = native_admin
    pg_dump_major = int(subprocess.check_output(["pg_dump", "--version"], text=True).split()[2].split(".")[0])
    if pg_dump_major < admin.info.server_version // 10000:
        pytest.skip("pg_dump must be at least as new as the test server")
    name = "recovery_" + uuid4().hex[:12] + "_test"
    scratch = name + "_verify"
    created = []
    # Match the native, unprivileged schema owner, including FORCE ROW LEVEL SECURITY.
    password = secrets.token_urlsafe(32)
    admin.execute(
        sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(name), sql.Literal(password))
    )
    try:
        for database in (name, scratch):
            admin.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(database), sql.Identifier(name))
            )
            created.append(database)
        source = url.set(database=name, username=name, password=password)
        config = settings.model_copy(
            update={
                "database_url": SecretStr(
                    source.set(drivername="postgresql+psycopg").render_as_string(hide_password=False)
                )
            }
        )
        command.upgrade(migration_config(config), "head")
        with TestClient(create_app(config)) as client:
            actor = client.app.state.identity.bootstrap_owner("admin", PASSWORD)
            client.app.state.connections.create(actor, "demo", "0054321", SecretStr(KEY))
        # pg_dump needs the Unix socket directory and port as separate arguments.
        tools_url = source
        if not source.host and str(source.query.get("host", "")).startswith("/"):
            tools_url = source.set(host=source.query["host"], port=int(source.query.get("port", "5432")))
        dump = _restore_test(config, tools_url, tmp_path)
        assert dump.stat().st_size and dump.stat().st_mode & 0o077 == 0
        consume_receipt(dump.stem, SCHEMA_REVISION, tmp_path)
        with pytest.raises(DomainError):
            consume_receipt(dump.stem, SCHEMA_REVISION, tmp_path)
        wrong = config.model_copy(update={"encryption_key": SecretStr(Fernet.generate_key().decode())})
        with pytest.raises(DomainError):
            _restore_test(wrong, tools_url, tmp_path)
        with psycopg.connect(source.render_as_string(hide_password=False)) as live:
            assert live.execute("SELECT count(*) FROM pack_v2.users").fetchone() == (1,)
        with psycopg.connect(source.set(database=scratch).render_as_string(hide_password=False)) as check:
            assert check.execute("SELECT to_regnamespace('pack_v2')").fetchone() == (None,)
    finally:
        for database in created:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database)))
        admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))


def test_admin_scoped_staff_with_runtime_role(setup_orders, owner, identity, db, limited_role):
    orders, _, connections, account, _ = setup_orders
    second = connections.create(owner, "OTHER", "999999", SecretStr(KEY))
    execute(orders, owner, account, db)
    key = f"{account}:id:4001"
    rights = frozenset({"orders"})
    identity.create_user(owner, "local-admin", PASSWORD, "admin", rights, [account], [key])
    identity.create_user(owner, "other-team", PASSWORD, "packer", rights, [second], [])
    identity.create_user(owner, "all-stores", PASSWORD, "packer", rights, [account], None)
    with TestClient(create_app(limited_role), follow_redirects=False) as c:
        login(c, "local-admin")
        headers = {"x-csrf-token": c.get("/api/v2/me").json()["csrf"]}
        page = c.get("/settings?tab=staff")
        assert page.status_code == 200 and "OTHER" not in page.text and key in page.text
        assert c.get("/api/v2/users").json() == []
        user = dict(
            login="local-staff",
            role="packer",
            sections=["orders"],
            account_ids=[str(account)],
            warehouse_ids=[key],
        )
        for extra in (
            {"account_ids": None},
            {"warehouse_ids": None},
            {"role": "admin"},
            {"sections": ["export"]},
            {"account_ids": [str(second)]},
        ):
            assert (
                c.post(
                    "/api/v2/users", json={**user, **extra, "password": PASSWORD}, headers=headers
                ).status_code
                == 403
            )
        created = c.post("/api/v2/users", json={**user, "password": PASSWORD}, headers=headers)
        assert created.status_code == 201
        uid = created.json()["id"]
        assert [x["id"] for x in c.get("/api/v2/users").json()] == [uid]
        edit = {**user, "revision": 0, "active": True}
        assert (
            c.patch(f"/api/v2/users/{uid}", json={**edit, "warehouse_ids": None}, headers=headers).status_code
            == 403
        )
        assert (
            c.patch(f"/api/v2/users/{uid}", json={**edit, "sections": []}, headers=headers).status_code == 200
        )


def test_warehouse_scope_same_account_and_same_external_id(setup_orders, owner, identity, db, limited_role):
    from test_orders import posting

    orders, _, connections, account, remote = setup_orders
    second = connections.create(owner, "OTHER", "999999", SecretStr(KEY))
    execute(orders, owner, second, db)
    remote.postings.append(
        posting(
            "701-123-1",
            order_id=701,
            order_number="701-123",
            scanit="ii990000002",
            barcodes={"upper_barcode": "701-123-1", "lower_barcode": "ii990000002"},
            tracking_number="other-tracking",
            parent_posting_number=None,
            related_postings={"related_posting_numbers": []},
            delivery_method={"warehouse_id": 4002, "warehouse": "Склад 2"},
        )
    )
    execute(orders, owner, account, db)
    with db.transaction() as tx:
        ids = {(s.account_id, s.warehouse_id): s.id for s in tx.scalars(select(Shipment))}
    assert len(ids) == 3
    key = f"{account}:id:4001"
    employee = identity.create_user(
        owner,
        "limitedwh",
        PASSWORD,
        "packer",
        frozenset({"pack", "orders", "returns", "reports", "stickers"}),
        warehouse_ids=[key],
    )
    assert employee.warehouse_ids == {key}
    with pytest.raises(DomainError):
        identity.create_user(owner, "badwh", PASSWORD, "packer", employee.sections, [second], [key])
    with TestClient(create_app(limited_role), follow_redirects=False) as c:
        login(c, "limitedwh")
        assert c.get("/api/v2/navigation/counts").json()["orders"] == 1
        assert c.get(f"/api/v2/orders/{ids[account, '4001']}").status_code == 200
        for forbidden in (ids[account, "4002"], ids[second, "4001"]):
            assert c.get(f"/api/v2/orders/{forbidden}").status_code in (403, 404)
        assert "701-123-1" not in c.get("/pack").text
        assert "701-123-1" not in c.get("/pack/orders-sheet").text
        with c.app.state.db.transaction(employee) as tx:
            assert set(tx.scalars(select(Shipment.id))) == {ids[account, "4001"]}
        with c.app.state.db.transaction() as tx:
            assert len(list(tx.scalars(select(Shipment.id)))) == 3
        identity.update_user(
            owner,
            employee.id,
            0,
            login=employee.login,
            role="packer",
            sections=employee.sections,
            active=True,
            password=None,
            warehouse_ids=[],
        )
        assert c.get("/api/v2/me").status_code == 401
        login(c, "limitedwh")
        assert c.get("/api/v2/navigation/counts").json()["orders"] == 0


def test_warehouse_returns(operations, owner, identity, limited_role):
    from datetime import date
    from uuid import UUID

    sync_returns(operations, owner)
    account = operations[2][3]
    employee = identity.create_user(
        owner, "whreturns", PASSWORD, "packer", frozenset({"returns"}), warehouse_ids=[f"{account}:id:4001"]
    )
    with TestClient(create_app(limited_role)) as c:
        login(c, employee.login)
        service = c.app.state.returns
        day = date(2026, 11, 28)
        assert c.get("/api/v2/returns/daily-preview?day=2026-11-28").json()["count"] == 1
        made = service.create_daily(employee, uuid4(), day)
        assert service.detail(employee, UUID(made["act_id"]))["total"] == 1
