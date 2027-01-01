"""Native login does not replace browser cookies; adapters reuse existing services."""

from datetime import date
from uuid import UUID

from conftest import PASSWORD, login
from test_instance_data import pipeline as pipeline  # noqa: F401
from test_operations import operations as operations  # noqa: F401
from test_operations import sync_returns
from test_readiness import ready_pipeline as ready_pipeline  # noqa: F401

from pack_v2.web.deps import COOKIE


def test_native_login_keeps_web_session_and_never_echoes_password(owner, client):
    login(client)
    browser = client.cookies.get(COOKIE)
    result = client.post("/api/v2/mobile/login", json={"login": "admin", "password": PASSWORD})
    assert result.status_code == 200 and "set-cookie" not in result.headers
    data = result.json()
    assert data["session_token"] != browser and data["csrf"] and data["protocol"] == 1
    assert data["user"]["sections"] == ["pack", "returns"]
    assert PASSWORD not in result.text and "password" not in result.text
    assert client.cookies.get(COOKIE) == browser
    assert client.app.state.identity.current(browser)
    assert client.app.state.identity.current(data["session_token"])
    sessions = client.app.state.identity.security(client.app.state.identity.current(browser))["sessions"]
    assert {s["channel"] for s in sessions} == {"Браузер", "Мобильное приложение"}
    assert (
        client.post("/api/v2/mobile/login", json={"login": "admin", "password": "wrong"}).status_code == 401
    )


def test_native_permissions_and_logout(operations, owner, identity, client):
    identity.create_user(owner, "returns-only", PASSWORD, "packer", frozenset({"returns"}))
    result = client.post("/api/v2/mobile/login", json={"login": "returns-only", "password": PASSWORD}).json()
    client.cookies.clear()
    client.cookies.set(COOKIE, result["session_token"])
    data = client.get("/api/v2/mobile/bootstrap").json()
    assert data["user"]["sections"] == ["returns"]
    assert list(data["accounts"]) == ["returns"]
    assert client.get("/api/v2/assembly/board").status_code == 403
    assert client.post("/api/v2/mobile/logout", json={}).status_code == 403
    assert client.post("/api/v2/mobile/logout", json={}, headers={"X-CSRF-Token": result["csrf"]}).json() == {
        "ok": True
    }
    assert client.get("/api/v2/mobile/bootstrap").status_code == 401


def test_no_mobile_access_does_not_create_a_usable_session(owner, identity, client):
    identity.create_user(owner, "no-mobile", PASSWORD, "packer", frozenset({"products"}))
    response = client.post("/api/v2/mobile/login", json={"login": "no-mobile", "password": PASSWORD})
    assert response.status_code == 403 and "session_token" not in response.text


def test_mobile_returns_workspace_has_real_counters_and_acts(operations, owner, client):
    row = sync_returns(operations, owner)[0]
    login(client)
    response = client.get("/api/v2/mobile/returns?day=2026-11-28")
    assert response.status_code == 200
    data = response.json()
    expected = operations[0].daily_preview(owner, date(2026, 11, 28))
    assert data["preview"]["count"] == expected["count"]
    assert data["preview"]["counters"] == expected["counters"]
    assert data["pickup"]["total"] == operations[0].listing(owner, state="pickup")["total"]
    assert row["id"] in {item["id"] for item in operations[0].listing(owner, state="all")["items"]}
    assert set(data["preview"]["counters"]) == {"pickup", "acceptance"}
    assert isinstance(data["acts"], list)
    assert "PRIVATE-API-KEY" not in response.text
    bootstrap = client.get("/api/v2/mobile/bootstrap").json()
    assert bootstrap["accounts"]["pack"] and bootstrap["accounts"]["returns"]
    assert client.get("/api/v2/mobile/returns?day=2999-01-01").status_code == 400
    assert client.get("/api/v2/mobile/returns?account_id=" + str(UUID(int=123))).status_code == 404


def test_mobile_body_and_validation_do_not_leak_secrets(client):
    secret = "not-to-be-echoed-" * 20
    response = client.post("/api/v2/mobile/login", json={"login": "admin", "password": secret})
    assert response.status_code == 422 and secret not in response.text
    assert client.post("/api/v2/mobile/login", content=b"x" * 17000).status_code == 413
