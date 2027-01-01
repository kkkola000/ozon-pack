import importlib.util
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from conftest import PASSWORD, login
from cryptography.fernet import Fernet

from pack_v2.infrastructure.config import Settings
from pack_v2.infrastructure.crypto import PURPOSES, SecretBox
from pack_v2.modules.identity.api import RevokeInput, TemplateInput
from pack_v2.modules.identity.control import change_template, revoke
from pack_v2.modules.identity.domain import Principal, may_delegate, may_manage
from pack_v2.modules.reports.prices import check_cost_access
from pack_v2.shared.errors import Conflict, Forbidden


def principal(role, sections=(), accounts=None, warehouses=None):
    return Principal(uuid4(), "test", role, frozenset(sections), accounts, warehouses)


@pytest.mark.parametrize("purchase,profit,export", list(product((False, True), repeat=3)))
def test_independent_finance_and_export(purchase, profit, export):
    rights = {k for k, v in (("purchase_cost", purchase), ("economics", profit), ("export", export)) if v}
    worker = principal("packer", rights | {"reports"})
    assert worker.can("purchase_cost") == purchase
    assert worker.can("economics") == profit
    assert worker.can("export") == export
    assert worker.can("printing")
    if purchase and profit:
        check_cost_access(worker)
    else:
        with pytest.raises(Forbidden):
            check_cost_access(worker)


def test_manager_scope_includes_every_dimension():
    account = uuid4()
    own = frozenset([account])
    warehouse = frozenset([str(account) + ":id:1"])
    admin = principal("admin", ["pack", "orders"], own, warehouse)
    assert admin.can("staff") and not admin.can("settings")
    assert may_manage(admin, principal("packer", ["orders"], own, warehouse))
    assert not may_manage(admin, principal("admin", ["pack"], own, warehouse))
    assert not may_manage(admin, principal("owner"))
    for right, accounts, stores in [
        ("pack", None, warehouse),
        ("orders", own, None),
        ("export", own, warehouse),
        ("pack", [uuid4()], warehouse),
        ("orders", own, ["other"]),
    ]:
        assert not may_delegate(admin, "packer", {right}, accounts, stores)
    assert not admin.can("integrations")
    assert not principal("admin").can("integrations")
    assert principal("owner").can("integrations")


def test_offline_key_rotation_keeps_history(tmp_path):
    p = Path(__file__).parents[1] / "deploy/create_keyring.py"
    spec = importlib.util.spec_from_file_location("keygen", p)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    prefix = tmp_path / "initial"
    new = tmp_path / "next"
    env = tmp_path / "test.env"
    legacy = Fernet.generate_key().decode()
    env.write_text(
        "PACK_V2_DATABASE_URL=postgresql+psycopg://localhost/pack_test\n"
        + "PACK_V2_SECRET_KEY="
        + "s" * 40
        + "\nPACK_V2_ENCRYPTION_KEY="
        + legacy
        + "\n"
    )
    module.prepare(prefix, env)
    env.write_text(env.read_text() + "PACK_V2_KEYRING_FILE=" + str(prefix) + "\n")
    initial = Settings(_env_file=env)
    module.prepare(new, env)
    assert new.stat().st_mode & 0o777 == 0o600
    after = Settings(_env_file=env, keyring_file=new)
    for purpose in PURPOSES:
        assert len(after.keyring[purpose]) == 2
        old = SecretBox.for_purpose(initial, purpose)
        box = SecretBox.for_purpose(after, purpose)
        assert box.open(old.seal(b"demo")) == b"demo"
        assert box.open(SecretBox(legacy).seal(b"legacy")) == b"legacy"
        assert box.open(box.seal(b"new")) == b"new"
    with pytest.raises(FileExistsError):
        module.prepare(new, env)


def test_templates_are_snapshots_and_admin_scoped(db, identity, owner):
    initial = change_template(db, owner, TemplateInput(title="Склад", sections=["orders"]))
    rights = identity.templates(owner)[0]["sections"]
    worker = identity.create_user(owner, "operator", PASSWORD, "packer", frozenset(rights))
    admin = identity.create_user(owner, "supervisor", PASSWORD, "admin", frozenset(rights))
    assert [row["login"] for row in identity.list_users(admin)] == ["operator"]
    with pytest.raises(Forbidden):
        change_template(db, admin, TemplateInput(title="Test"))
    change_template(db, owner, TemplateInput(**initial, title="Склад 2", sections=["export"]))
    assert not identity.templates(admin)
    with pytest.raises(Conflict):
        change_template(db, owner, TemplateInput(**initial, remove=True))
    assert identity.list_users(admin)[0]["sections"] == ["orders"]
    with pytest.raises(Forbidden):
        identity.update_user(
            admin,
            worker.id,
            0,
            login="operator",
            role="packer",
            active=True,
            sections=frozenset({"orders", "export"}),
            password=None,
        )
    assert identity.list_users(admin)[0]["revision"] == 0
    identity.update_user(
        admin, worker.id, 0, login="operator", role="packer", active=True, sections=frozenset(), password=None
    )
    assert identity.list_users(admin)[0]["revision"] == 1
    change_template(db, owner, TemplateInput(id=initial["id"], revision=1, remove=True))
    assert not identity.templates(owner)


def test_selective_session_end_and_status(db, identity, owner):
    key = identity.authenticate(owner.login, PASSWORD, "local", None)
    other = identity.authenticate(owner.login, PASSWORD, "local", None)
    saved = identity.current(key)
    target = identity.current(other)
    assert len(identity.security(saved)["sessions"]) == 2
    assert revoke(db, saved, RevokeInput(session_id=target.session_id)) == {"count": 1}
    assert identity.current(other) is None and identity.current(key)
    assert revoke(db, saved, RevokeInput(all_others=True)) == {"count": 0}
    assert identity.current(key)
    with pytest.raises(Forbidden):
        identity.security(SimpleNamespace(user=principal("admin")))


def test_security_settings_and_owner_only_api(client, identity, owner):
    login(client)
    csrf = {"x-csrf-token": client.get("/api/v2/me").json()["csrf"]}
    page = client.get("/settings?tab=security")
    assert page.status_code == 200 and "Текущий сеанс" in page.text
    data = {"title": "Обычный сотрудник", "sections": ["pack"]}
    assert client.post("/api/v2/staff-templates", json=data).status_code == 403
    assert client.post("/api/v2/staff-templates", headers=csrf, json=data).status_code == 200
    assert "Обычный сотрудник" in client.get("/settings?tab=staff").text
    identity.create_user(owner, "manager", PASSWORD, "admin", frozenset({"pack", "orders", "reports"}))
    client.cookies.clear()
    login(client, "manager")
    headers = {"x-csrf-token": client.get("/api/v2/me").json()["csrf"]}
    assert client.get("/settings?tab=staff").status_code == 200
    for tab in ("accounts", "commerce", "security", "updates"):
        assert client.get("/settings?tab=" + tab).status_code == 403
    assert (
        client.post("/api/v2/security/revoke", json={"all_others": True}, headers=headers).status_code == 403
    )
    assert client.get("/api/v2/accounts").status_code == 403
    assert client.get("/reports/export.csv").status_code == 403
    assert client.get("/reports/prices/excel?account_id=" + str(uuid4())).status_code == 403
    assert (
        client.post(
            "/api/v2/catalog/commerce", data={"csrf": headers["x-csrf-token"], "login": "test"}
        ).status_code
        == 403
    )


def test_login_alert_and_per_user_revocation(client, identity, owner, db):
    from pack_v2.infrastructure.models import AuditEvent

    worker = identity.create_user(owner, "operator", PASSWORD, "packer", frozenset({"pack"}))
    tokens = [identity.authenticate(worker.login, PASSWORD, "local", None) for _ in range(2)]
    login(client)
    csrf = {"x-csrf-token": client.get("/api/v2/me").json()["csrf"]}
    page = "/settings?tab=security"
    with db.transaction() as tx:
        tx.add_all(AuditEvent(kind="login_failed") for _ in range(4))
    assert "Проверьте события ниже" not in client.get(page).text
    with db.transaction() as tx:
        tx.add(AuditEvent(kind="login_failed", details={"secret": "not-for-display"}))
    html = client.get(page).text
    assert "Проверьте события ниже" in html and "not-for-display" not in html
    assert all(t not in html for t in tokens)
    response = client.post(
        "/api/v2/security/revoke", headers=csrf, json={"all_others": True, "user_id": str(worker.id)}
    )
    assert response.json() == {"count": 2}
    assert all(identity.current(t) is None for t in tokens)
    assert client.get("/api/v2/me").status_code == 200
