"""IP discovery and an atomic host change preserve the installed application's secrets."""

import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import login
from fastapi.testclient import TestClient

from pack_v2.bootstrap.app import create_app
from pack_v2.cli import generate_env
from pack_v2.infrastructure.config import Settings

spec = importlib.util.spec_from_file_location(
    "deploy_public_access", Path(__file__).resolve().parents[1] / "deploy" / "public_access.py"
)
access = importlib.util.module_from_spec(spec)
spec.loader.exec_module(access)
run_python = subprocess.run


@pytest.fixture(autouse=True)
def no_real_discovery(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("Discovery must use synthetic interfaces and HTTP responses")

    monkeypatch.setattr(access.subprocess, "run", blocked)
    monkeypatch.setattr(access, "urlopen", blocked)


def interfaces(monkeypatch, values):
    result = SimpleNamespace(stdout=json.dumps([{"addr_info": values}]))
    monkeypatch.setattr(access.subprocess, "run", lambda *args, **kwargs: result)


def test_public_interface_address_does_not_query_an_external_service(monkeypatch):
    interfaces(
        monkeypatch,
        [
            {"family": "inet", "local": "10.0.0.5"},
            {"family": "inet", "local": None},
            {"family": "inet", "local": "224.0.0.1"},
            {"family": "inet", "local": "8.8.8.8"},
        ],
    )
    assert access.discover_ip() == "8.8.8.8"


def test_nat_uses_a_bounded_https_request(monkeypatch):
    interfaces(monkeypatch, [{"family": "inet", "local": "10.0.0.5"}])
    calls = []

    def response(url, timeout):
        calls.append((url, timeout))
        return io.BytesIO(b"8.8.4.4\n")

    monkeypatch.setattr(access, "urlopen", response)
    assert access.discover_ip() == "8.8.4.4"
    assert calls == [("https://api.ipify.org", 5)]


@pytest.mark.parametrize("value", [b"*", b"127.0.0.1", b"10.0.0.1", b"224.0.0.1", b"::1"])
def test_nat_response_cannot_allow_an_arbitrary_host(monkeypatch, value):
    interfaces(monkeypatch, [])
    monkeypatch.setattr(access, "urlopen", lambda *args, **kwargs: io.BytesIO(value))
    with pytest.raises(ValueError):
        access.discover_ip()


@pytest.mark.parametrize(
    "value",
    ["10.0.0.1", "192.168.1.1", "0.0.0.0", "127.0.0.1", "224.0.0.1", "http://8.8.8.8", "8.8.8.8:8001", "::1"],
)
def test_ip_override_requires_a_concrete_ipv4(value):
    with pytest.raises(ValueError):
        access.validate_ip(value)


def test_configuration_secures_hosts_and_preserves_private_ownership(tmp_path):
    path = tmp_path / ".env.v2"
    generate_env(path, native_postgres=True)
    original = path.read_text()
    before = path.stat()
    access.configure(path, "8.8.8.8")
    after = path.stat()

    def strip_access(value):
        return [
            line
            for line in value.splitlines()
            if not line.startswith(
                ("PACK_V2_ALLOWED_HOSTS=", "PACK_V2_ENVIRONMENT=", "PACK_V2_SECURE_COOKIES=")
            )
        ]

    assert strip_access(original) == strip_access(path.read_text())
    assert (before.st_uid, before.st_gid) == (after.st_uid, after.st_gid)
    assert after.st_mode & 0o777 == 0o600
    settings = Settings(_env_file=path)
    assert settings.allowed_hosts == ["8.8.8.8", "127.0.0.1"]
    assert settings.environment == "production" and settings.secure_cookies
    assert "*" not in settings.allowed_hosts
    access.configure(path, "8.8.8.8")
    assert path.stat().st_ino == after.st_ino
    assert list(tmp_path.iterdir()) == [path]
    access.configure(path, "panel.example.org")
    assert Settings(_env_file=path).allowed_hosts == ["panel.example.org", "127.0.0.1"]
    assert strip_access(original) == strip_access(path.read_text())


def test_configuration_refuses_a_symlink(tmp_path):
    original, link = tmp_path / "original.env", tmp_path / "link.env"
    generate_env(original, native_postgres=True)
    content = original.read_bytes()
    link.symlink_to(original)
    with pytest.raises(ValueError):
        access.configure(link, "8.8.8.8")
    assert original.read_bytes() == content


def test_configuration_runs_in_isolated_installed_python(tmp_path):
    path = tmp_path / ".env.v2"
    generate_env(path, native_postgres=True)
    result = run_python(
        [sys.executable, "-I", str(spec.origin), "--ip", "8.8.8.8", "--env-file", str(path)],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert result.stdout.strip() == "8.8.8.8"
    assert "8.8.8.8" in Settings(_env_file=path).allowed_hosts


def test_application_accepts_the_configured_ip_and_rejects_another_host(tmp_path, settings, db, owner):
    path = tmp_path / ".env.v2"
    generate_env(path, native_postgres=True)
    access.configure(path, "8.8.8.8")
    configured = Settings(_env_file=path)
    fields = settings.model_dump()
    fields.update(
        allowed_hosts=configured.allowed_hosts,
        environment=configured.environment,
        secure_cookies=configured.secure_cookies,
    )
    with TestClient(
        create_app(Settings(**fields)),
        base_url="https://8.8.8.8",
        follow_redirects=False,
        client=("127.0.0.1", 12345),
    ) as client:
        assert client.get("/login").status_code == 200
        assert client.get("/readyz").status_code == 200
        assert client.get("/api/v2/me").status_code == 401
        assert client.get("http://8.8.8.8/login").status_code == 403
        assert client.get("http://127.0.0.1:8001/readyz").status_code == 200
        assert client.get("http://127.0.0.1:8001/healthz").status_code == 200
        assert client.get("http://127.0.0.1:8001/login").status_code == 403
        assert client.get("https://127.0.0.1/login").status_code == 403
        assert login(client).status_code == 303
        assert client.cookies.jar and all(c.secure for c in client.cookies.jar)
        assert client.get("/api/v2/me").status_code == 200
        assert client.get("/login", headers={"host": "attacker.example"}).status_code == 400


@pytest.mark.parametrize(
    "domain",
    [
        "",
        "*.example.org",
        "https://panel.example.org",
        "panel.example.org:8001",
        "user@panel.example.org",
        "a..org",
        "bad_name.org",
        "127.0.0.1",
        "a.org;return 200",
        "a.org\nserver {}",
    ],
)
def test_domain_requires_one_literal_host(domain):
    with pytest.raises(ValueError):
        access.validate_domain(domain)


def test_domain_normalizes_idna_and_case():
    assert access.validate_domain(" Панель.РФ. ") == "панель.рф".encode("idna").decode("ascii")


@pytest.fixture
def deployment(monkeypatch, tmp_path):
    for attr in ("CERTS", "WEBROOT", "NGINX", "UNITS"):
        directory = tmp_path / attr.lower()
        directory.mkdir()
        monkeypatch.setattr(access, attr, directory)
    monkeypatch.setattr(access, "CERTBOT", tmp_path / "venv/bin/certbot")
    commands = []
    monkeypatch.setattr(access, "run", lambda *args: commands.append(args))
    return commands


@pytest.mark.parametrize("host,is_ip", [("panel.example.org", False), ("8.8.8.8", True)])
def test_installer_requests_a_single_cert_and_schedules_renewal(deployment, host, is_ip):
    access.setup_https(host, is_ip=is_ip)
    assert "--require-hashes" in deployment[1]
    assert deployment[1][-1].endswith("requirements-certbot.lock")
    challenge = (access.NGINX / "ozon-pack-v2-acme.conf").read_text()
    assert f"server_name {host};" in challenge
    assert "/.well-known/acme-challenge/" in challenge
    assert "proxy_pass" not in challenge and f"return 308 https://{host}$request_uri" in challenge
    (issue,) = [cmd for cmd in deployment if cmd[0] == str(access.CERTBOT)]
    assert issue[1] == "certonly" and "--non-interactive" in issue
    assert issue[issue.index("-w") + 1] == str(access.WEBROOT)
    assert issue[issue.index("--cert-name") + 1] == access.lineage(host)
    assert deployment.index(("systemctl", "reload", "nginx.service")) < deployment.index(issue)
    tls = (access.NGINX / "ozon-pack-v2-https.conf").read_text()
    assert f"server_name {host};" in tls and f"/{access.lineage(host)}/fullchain.pem" in tls
    assert "proxy_pass http://127.0.0.1:8001" in tls
    assert "proxy_set_header X-Forwarded-Proto https;" in tls
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in tls
    assert "$http_host !~*" in tls and "$ssl_server_name !~*" in tls
    if is_ip:
        assert issue[-4:] == ("--preferred-profile", "shortlived", "--ip-address", host)
        assert "ssl_reject_handshake on;" not in tls
    else:
        assert issue[-2:] == ("-d", host) and "--ip-address" not in issue
        assert "ssl_reject_handshake on;" in tls
    service = (access.UNITS / f"{access.TIMER}.service").read_text()
    assert f"{access.CERTBOT} renew " in service
    assert f"--cert-name {access.lineage(host)}" in service
    assert '--deploy-hook "/usr/bin/systemctl reload nginx.service"' in service
    assert "00,06,12,18:00:00" in (access.UNITS / f"{access.TIMER}.timer").read_text()
    assert deployment[-1] == ("systemctl", "is-active", "--quiet", f"{access.TIMER}.timer")


def test_failed_domain_switch_preserves_managed_files(deployment, monkeypatch, tmp_path):
    access.setup_https("8.8.8.8", is_ip=True)

    def snapshot():
        return {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    original = snapshot()

    def fail_issue(*args):
        if "certonly" in args:
            raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(access, "run", fail_issue)
    with pytest.raises(subprocess.CalledProcessError):
        access.setup_https("panel.example.org", is_ip=False)
    assert snapshot() == original


def test_installer_does_not_replace_unmanaged_configuration(deployment):
    unmanaged = access.NGINX / "ozon-pack-v2-https.conf"
    unmanaged.write_text("existing configuration")
    with pytest.raises(ValueError):
        access.setup_https("panel.example.org", is_ip=False)
    assert unmanaged.read_text() == "existing configuration"
    assert all("certonly" not in cmd for cmd in deployment)


def test_domain_http_guard_survives_failed_first_certificate(deployment, monkeypatch):
    host = "panel.example.org"
    challenge = access.NGINX / "ozon-pack-v2-acme.conf"

    def fail_issue(*args):
        if "certonly" in args:
            raise subprocess.CalledProcessError(1, args)

    with monkeypatch.context() as patch:
        patch.setattr(access, "run", fail_issue)
        with pytest.raises(subprocess.CalledProcessError):
            access.setup_https(host, is_ip=False)
    guard = challenge.read_text()
    assert "server_name ~^www[.] ~^[0-9.]+$" in guard
    assert "return 444;" in guard and "return 308" not in guard
    access.setup_https(host, is_ip=False)
    config = challenge.read_text()
    assert config.startswith(guard)
    assert 'if ($http_host !~* "^panel[.]example[.]org(:80)?$")' in config
    assert "return 308 https://panel.example.org$request_uri;" in config
    access.setup_https("8.8.8.8", is_ip=True)
    assert "return 444;" not in challenge.read_text()


def test_local_stage_then_https_preserves_secrets(tmp_path):
    env = tmp_path / "env"
    env.write_text("SECRET=keep\nPACK_V2_SECURE_COOKIES=false\n")
    cmd = [sys.executable, "-I", str(access.__file__), "--env-file", str(env)]
    run_python([*cmd, "--local-only"], check=True)
    assert 'PACK_V2_ALLOWED_HOSTS=["127.0.0.1"]' in env.read_text()
    assert "PACK_V2_SECURE_COOKIES=true" in env.read_text()
    assert "PACK_V2_ENVIRONMENT=production" in env.read_text()
    run_python([*cmd, "--domain", "panel.example.org"], check=True)
    assert 'PACK_V2_ALLOWED_HOSTS=["panel.example.org", "127.0.0.1"]' in env.read_text()
    assert "SECRET=keep" in env.read_text()
