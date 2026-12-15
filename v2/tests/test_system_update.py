"""Exercise the update boundary without GitHub, sudo, or changing system services."""

import importlib.util
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from conftest import PASSWORD, login
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_assembly import assembly as assembly  # noqa: F401
from test_assembly import opened
from test_orders import setup_orders as setup_orders  # noqa: F401

from pack_v2.bootstrap.app import create_app
from pack_v2.cli import worker
from pack_v2.infrastructure.jobs import enqueue
from pack_v2.infrastructure.models import AuditEvent, Job
from pack_v2.integrations.models import MarketplaceAccount
from pack_v2.modules.assembly.models import AssemblySession
from pack_v2.modules.system_update import protocol
from pack_v2.modules.system_update.diagnostics import MSK
from pack_v2.modules.system_update.public import Updates
from pack_v2.modules.system_update.runner import WEB, WORKER, Runner, UpdateError


def initial(directory, **changes):
    directory.mkdir(exist_ok=True)
    (directory / "releases").mkdir(exist_ok=True)
    state = {
        "protocol": 1,
        "status": "idle",
        "maintenance": False,
        "safe_to_resume": True,
        "seen": [],
        "log": [],
    }
    state.update(changes)
    protocol.write(directory / "status.json", state)
    return state


@pytest.fixture
def updater(settings, db, owner, tmp_path):
    directory = tmp_path / "update"
    initial(directory)
    enabled = settings.model_copy(update={"updates_enabled": True, "updates_state_dir": directory})
    with TestClient(create_app(enabled), follow_redirects=False) as client:
        login(client)
        csrf = {"x-csrf-token": client.get("/api/v2/me").json()["csrf"]}
        yield client, directory, csrf


def available(directory):
    state = protocol.read(directory)
    state.update(
        status="succeeded",
        current_commit="a" * 40,
        checked_at=protocol.now(),
        available={"commit": "b" * 40, "version": "2.0.0a49", "schema": "0030_return_act_lines"},
    )
    protocol.write(directory / "status.json", state)


def test_update_is_opt_in_owner_only_and_csrf_protected(client, owner, identity, updater):
    login(client)
    assert client.get("/api/v2/system-update").json()["enabled"] is False
    active, directory, csrf = updater
    assert active.get("/settings?tab=updates").status_code == 200
    assert (
        active.post("/api/v2/system-update", json={"command_id": str(uuid4()), "action": "check"}).status_code
        == 403
    )
    assert (
        active.post(
            "/api/v2/system-update",
            headers=csrf,
            json={"command_id": str(uuid4()), "action": "check", "branch": "main"},
        ).status_code
        == 422
    )
    identity.create_user(owner, "update-admin", PASSWORD, "admin", frozenset({"products", "orders"}))
    active.cookies.clear()
    login(active, "update-admin")
    admin_csrf = {"x-csrf-token": active.get("/api/v2/me").json()["csrf"]}
    assert active.get("/api/v2/system-update").status_code == 403
    assert active.get("/settings?tab=updates").status_code == 403
    assert 'href="/settings?tab=updates"' not in active.get("/settings?tab=accounts").text
    assert (
        active.post(
            "/api/v2/system-update", headers=admin_csrf, json={"command_id": str(uuid4()), "action": "check"}
        ).status_code
        == 403
    )
    assert protocol.read(directory)["status"] == "idle"


def test_requests_are_durable_idempotent_and_pinned(updater):
    client, directory, csrf = updater
    body = {"command_id": str(uuid4()), "action": "check"}
    for _ in range(2):
        response = client.post("/api/v2/system-update", headers=csrf, json=body)
        assert response.status_code == 202
    state = protocol.read(directory)
    assert state["status"] == "queued" and len(state["seen"]) == 1
    assert json.loads((directory / "check-request.json").read_text())["id"] == body["command_id"]
    assert (
        client.post(
            "/api/v2/system-update", headers=csrf, json={**body, "command_id": str(uuid4())}
        ).status_code
        == 409
    )
    available(directory)
    bad = {"command_id": str(uuid4()), "action": "update", "target": "c" * 40}
    assert client.post("/api/v2/system-update", headers=csrf, json=bad).status_code == 409
    result = client.post("/api/v2/system-update", headers=csrf, json={**bad, "target": "b" * 40})
    assert result.status_code == 202 and result.json()["state"]["maintenance"]
    assert client.post("/api/v2/catalog/items", headers=csrf, json={}).status_code == 503
    assert client.get("/api/v2/system-update").status_code == 200
    assert client.get("/readyz").status_code == 200


def test_error_download_filters_moscow_dates_and_omits_payloads(updater, db, owner, identity):
    client, directory, csrf = updater
    today = datetime.now(MSK).date()
    midnight = datetime.combine(today, datetime.min.time(), MSK)
    initial(
        directory,
        status="failed",
        action="check",
        finished_at=midnight.isoformat(),
        message="Не удалось получить версию из GitHub",
    )
    assert (
        client.post(
            "/api/v2/system-update", headers=csrf, json={"command_id": str(uuid4()), "action": "check"}
        ).status_code
        == 202
    )
    with db.transaction() as tx:
        account = MarketplaceAccount(id=uuid4(), marketplace="yandex", title="yonder")
        tx.add(account)
        tx.add_all(
            [
                AuditEvent(
                    kind="catalog_sync_failed",
                    created_at=midnight,
                    details={
                        "account_id": str(account.id),
                        "message": "synthetic private message",
                        "db_error": {"sqlstate": "23505", "constraint": "uq_offer_refs_identity"},
                        "payload": "synthetic private request",
                    },
                ),
                AuditEvent(kind="print_delivery_result", created_at=midnight, details={"state": "uncertain"}),
                AuditEvent(kind="print_delivery_result", created_at=midnight, details={"state": "submitted"}),
                AuditEvent(
                    kind="assembly_error",
                    created_at=midnight - timedelta(seconds=1),
                    details={"code": "old_scan"},
                ),
                Job(
                    kind="documents.label",
                    dedup_key="synthetic private job key",
                    status="failed",
                    finished_at=midnight,
                    payload={"api_key": "synthetic private key"},
                ),
            ]
        )
    assert client.post("/api/v2/system-update", headers=csrf, json={"action": "invalid"}).status_code == 422
    response = client.get("/api/v2/system-update/errors.txt", params={"since": today, "until": today})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert (
        response.headers["content-disposition"]
        == f'attachment; filename="pack-v2-errors-{today}_{today}.txt"'
    )
    for value in (
        "Яндекс Маркет · yonder",
        "sqlstate=23505",
        "constraint=uq_offer_refs_identity",
        "state=uncertain",
        "status=422",
        "documents.label",
        "Не удалось получить версию из GitHub",
    ):
        assert value in response.text
    for value in ("synthetic private", "old_scan", "state=submitted"):
        assert value not in response.text
    default = client.get("/api/v2/system-update/errors.txt")
    start = today - timedelta(days=6)
    assert f"Период {start:%d.%m.%Y} — {today:%d.%m.%Y}" in default.text
    assert (
        client.get("/api/v2/system-update/errors.txt", params={"since": today, "until": start}).status_code
        == 400
    )
    assert 'name="since"' in client.get("/settings?tab=updates").text
    identity.create_user(owner, "logs-admin", PASSWORD, "admin", frozenset({"logs"}))
    client.cookies.clear()
    login(client, "logs-admin")
    assert client.get("/api/v2/system-update/errors.txt").status_code == 403
    ordinary_log = client.get("/logs")
    assert ordinary_log.status_code == 200 and "http_error" not in ordinary_log.text


def test_active_assembly_prevents_update_and_worker_claims_pause(updater, db, owner, monkeypatch):
    client, directory, csrf = updater
    available(directory)
    body = {"command_id": str(uuid4()), "action": "update", "target": "b" * 40}
    service = client.app.state.updates
    monkeypatch.setattr(service, "active_assemblies", lambda: 1)
    response = client.post("/api/v2/system-update", headers=csrf, json=body)
    assert response.status_code == 409 and "активные сборки" in response.json()["detail"]
    assert protocol.read(directory)["maintenance"] is False
    monkeypatch.setattr(service, "active_assemblies", lambda: 0)
    with protocol.runtime_guard(directory) as first:
        assert first
        assert client.post("/api/v2/system-update", headers=csrf, json=body).status_code == 202
        with protocol.locked(directory / "runtime.lock") as exclusive:
            assert not exclusive
    with protocol.runtime_guard(directory) as next_request:
        assert not next_request
    with db.transaction() as tx:
        job = enqueue(tx, "identity.cleanup", "update-pause-test")
    worker(db, client.app.state.identity, once=True, updates_state_dir=directory)
    with db.transaction() as tx:
        assert tx.scalar(select(Job.status).where(Job.id == job)) == "pending"


@pytest.mark.parametrize("safe", [True, False])
def test_interrupted_service_is_reconciled_without_unsafe_resume(updater, safe):
    client, directory, _ = updater
    initial(
        directory,
        status="running",
        action="update",
        requested_at=(datetime.now(UTC) - timedelta(minutes=2)).isoformat(),
        maintenance=True,
        safe_to_resume=safe,
    )
    result = client.get("/api/v2/system-update").json()
    assert result["state"]["status"] == "failed"
    assert result["state"]["maintenance"] is not safe


def test_runtime_guard_does_not_swallow_application_errors(tmp_path):
    initial(tmp_path)
    with pytest.raises(ValueError, match="application"):
        with protocol.runtime_guard(tmp_path) as allowed:
            assert allowed
            raise ValueError("application")
    with protocol.locked(tmp_path / "runtime.lock") as acquired:
        assert acquired


@pytest.mark.parametrize("broken_state", [False, True])
def test_denied_runtime_guard_does_not_hold_up_the_updater(tmp_path, broken_state):
    initial(tmp_path, maintenance=True)
    if broken_state:
        (tmp_path / "status.json").write_text("invalid-json")
    with protocol.runtime_guard(tmp_path) as allowed:
        assert not allowed
        # The worker may be sleeping and a 503 response may still be streaming.
        # Neither is a business operation that should block the switch.
        with protocol.locked(tmp_path / "runtime.lock") as acquired:
            assert acquired


def test_running_operation_still_blocks_switch_until_it_finishes(tmp_path):
    initial(tmp_path)
    with protocol.runtime_guard(tmp_path) as allowed:
        assert allowed
        initial(tmp_path, maintenance=True)
        with protocol.locked(tmp_path / "runtime.lock") as acquired:
            assert not acquired
    with protocol.locked(tmp_path / "runtime.lock") as acquired:
        assert acquired


def test_paused_worker_releases_lock_before_waiting(tmp_path, monkeypatch):
    from pack_v2 import cli

    initial(tmp_path, maintenance=True)
    switches = []

    class Pause:
        stopped = False

        def is_set(self):
            return self.stopped

        def wait(self, seconds):
            assert seconds == 2
            with protocol.locked(tmp_path / "runtime.lock") as acquired:
                switches.append(acquired)
            self.stopped = True

    pause = Pause()
    monkeypatch.setattr(cli, "threading", SimpleNamespace(Event=lambda: pause))
    monkeypatch.setattr(cli, "signal", SimpleNamespace(SIGTERM=15, SIGINT=2, signal=lambda *_: None))
    # No database methods are available: a paused worker must not claim a job.
    worker(object(), object(), once=False, updates_state_dir=tmp_path)
    assert switches == [True]


def test_preflight_counts_real_active_sessions_and_ignores_expired_leases(assembly, owner, db, settings):
    view = opened(assembly, owner)
    service = Updates(db, settings)
    assert service.active_assemblies() == 1
    with db.transaction() as tx:
        tx.get(AssemblySession, UUID(view["id"])).lease_until = datetime.now(UTC) - timedelta(seconds=1)
    assert service.active_assemblies() == 0


class SimulatedRunner(Runner):
    """Use a real temporary git history; fake only remote fetch/build/service commands."""

    def __init__(self, repo, directory, remote_target, *, failure=None, active=0):
        super().__init__(repo, directory)
        self.remote_target, self.failure, self.active = remote_target, failure, active
        self.services, self.prepared = [], False

    def git(self, *args, **kwargs):
        if args[0] == "fetch":
            return super().git("update-ref", "refs/pack-v2-updater/latest", self.remote_target, output=False)
        assert "--hard" not in args
        return super().git(*args, **kwargs)

    def approved(self, commit):
        if self.failure == "approval" or commit != self.remote_target:
            raise UpdateError("Выпуск не утверждён")

    def prepare(self, target):
        self.prepared = True
        if self.failure == "prepare":
            raise UpdateError("Не удалось установить зависимости")
        candidate = self.directory / "releases" / self.state["id"] / "venv"
        candidate.mkdir(parents=True)
        return candidate

    def cli(self, python, command, **kwargs):
        if command == "backup" and self.failure == "backup":
            raise UpdateError("Ошибка копии")
        if command == "update-preflight":
            return json.dumps({"active_assemblies": self.active, "schema": "0030_return_act_lines"})
        if command == "migrate" and self.failure == "migration":
            raise UpdateError("Не удалось применить миграции v2")

    def service(self, operation, *units):
        self.services.append((operation, units))

    def health(self, version):
        if self.failure == "health" and version == "2.0.0a49":
            raise UpdateError("Новая версия не запустилась")

    def command(self, args, *rest, **kwargs):
        if args[0] == "/usr/bin/systemctl":
            return None
        return super().command(args, *rest, **kwargs)


@pytest.fixture
def history(tmp_path):
    repo, directory = tmp_path / "repo", tmp_path / "state"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], stderr=subprocess.DEVNULL, text=True
        ).strip()

    git("init", "-b", protocol.BRANCH)
    git("config", "user.name", "Updater Test")
    git("config", "user.email", "update@example.invalid")
    source = repo / "v2/src/pack_v2"
    (source / "bootstrap").mkdir(parents=True)
    (source / "__init__.py").write_text('__version__ = "2.0.0a48"\n')
    (source / "bootstrap/app.py").write_text('SCHEMA_REVISION = "0030_return_act_lines"\n')
    git("add", ".")
    git("commit", "-m", "original")
    old = git("rev-parse", "HEAD")
    (source / "__init__.py").write_text('__version__ = "2.0.0a49"\n')
    git("commit", "-am", "candidate")
    target = git("rev-parse", "HEAD")
    git("reset", "--keep", old)
    (repo / "v2/.venv").mkdir()
    initial(directory)
    return repo, directory, old, target, git


def queued(history, **kwargs):
    repo, directory, _, target, _ = history
    request = {"id": str(uuid4()), "action": "update", "target": target}
    initial(directory, **request, status="queued", requested_at=protocol.now(), maintenance=True)
    protocol.write(directory / "update-request.json", request)
    return SimulatedRunner(repo, directory, target, **kwargs)


def test_runner_updates_exact_commit_and_does_not_repeat(history):
    runner = queued(history)
    runner.run("update")
    repo, directory, _, target, git = history
    state = protocol.read(directory)
    assert state["status"] == "succeeded" and not state["maintenance"]
    assert git("rev-parse", "HEAD") == target
    assert (repo / "v2/.venv").is_symlink()
    assert runner.services == [("stop", (WEB, WORKER)), ("start", (WEB,)), ("start", (WORKER,))]
    before = list(runner.services)
    runner.run("update")
    assert runner.services == before


@pytest.mark.parametrize("problem", ["prepare", "active", "dirty", "diverged"])
def test_preflight_failures_preserve_running_code_and_local_changes(history, problem):
    repo, directory, old, _, git = history
    runner = queued(
        history, failure="prepare" if problem == "prepare" else None, active=1 if problem == "active" else 0
    )
    version = repo / "v2/src/pack_v2/__init__.py"
    if problem in {"dirty", "diverged"}:
        version.write_text('__version__ = "local-change"\n')
        if problem == "diverged":
            git("commit", "-am", "local commit")
            old = git("rev-parse", "HEAD")
    runner.run("update")
    state = protocol.read(directory)
    assert state["status"] == "failed" and not state["maintenance"]
    assert git("rev-parse", "HEAD") == old and runner.services == []
    if problem in {"dirty", "diverged"}:
        assert "local-change" in version.read_text()


def test_failed_start_with_unchanged_schema_restores_previous_environment(history):
    runner = queued(history, failure="health")
    runner.run("update")
    repo, directory, old, _, git = history
    state = protocol.read(directory)
    assert state["status"] == "failed" and not state["maintenance"]
    assert git("rev-parse", "HEAD") == old
    assert (repo / "v2/.venv").resolve() == repo / "v2/.venv-before-updater"
    assert any("Возвращена предыдущая" in row["text"] for row in state["log"])


def test_failed_migration_never_claims_database_rollback(history):
    runner = queued(history, failure="migration")
    runner.run("update")
    _, directory, _, target, git = history
    state = protocol.read(directory)
    assert state["status"] == "failed" and state["maintenance"]
    assert git("rev-parse", "HEAD") == target
    assert ("start", (WORKER,)) not in runner.services


def test_retrying_the_current_commit_can_finish_an_interrupted_migration(history):
    runner = queued(history, failure="migration")
    runner.run("update")
    _, directory, _, target, _ = history
    state = protocol.read(directory)
    request = {"id": str(uuid4()), "action": "update", "target": target}
    state.update(
        **request, status="queued", safe_to_resume=False, maintenance=True, requested_at=protocol.now()
    )
    protocol.write(directory / "status.json", state)
    protocol.write(directory / "update-request.json", request)
    runner.failure = None
    runner.run("update")
    assert protocol.read(directory)["status"] == "succeeded"
    assert protocol.read(directory)["maintenance"] is False


def test_failed_health_after_schema_change_keeps_new_code_and_pauses_work(history):
    repo, directory, old, _, git = history
    git("reset", "--keep", history[3])
    (repo / "v2/src/pack_v2/bootstrap/app.py").write_text('SCHEMA_REVISION = "0031_future_schema"\n')
    git("commit", "-am", "schema change")
    target = git("rev-parse", "HEAD")
    git("reset", "--keep", old)
    modified = (repo, directory, old, target, git)
    runner = queued(modified, failure="health")
    runner.run("update")
    state = protocol.read(directory)
    assert state["maintenance"] and state["status"] == "failed"
    assert git("rev-parse", "HEAD") == target
    assert ("start", (WORKER,)) not in runner.services


def test_candidate_build_uses_a_separate_environment_and_does_not_copy_secrets(history, monkeypatch):
    repo, directory, _, target, _ = history
    runner = Runner(repo, directory)
    runner.state = {"id": str(uuid4()), "protocol": 1, "status": "running"}
    (repo / "v2/.env.v2").write_text("PRIVATE-INSTALLATION-SECRET")
    commands = []
    original = runner.command

    def command(args, *rest, **kwargs):
        if args[0] == "git":
            return original(args, *rest, **kwargs)
        commands.append(args)
        if "venv" in args:
            (Path(args[-1]) / "bin").mkdir(parents=True)
        elif "-c" in args:
            return "2.0.0a49"

    monkeypatch.setattr(runner, "command", command)
    env = runner.prepare(runner.inspect(target))
    assert env != repo / "v2/.venv"
    assert (repo / "v2/.venv").is_dir() and not (repo / "v2/.venv").is_symlink()
    assert len(commands) == 5
    assert all(args[0] == str(env / "bin/python") for args in commands[1:])
    assert (repo / "v2/.env.v2").read_text() == "PRIVATE-INSTALLATION-SECRET"
    assert not list(directory.rglob(".env.v2"))


def test_installer_has_fixed_non_root_units_and_preserves_environment():
    path = Path(__file__).parents[1] / "deploy/install_updater.py"
    spec = importlib.util.spec_from_file_location("updater_installer", path)
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    assert installer.BRANCH == protocol.BRANCH == "main"
    rendered = installer.files(installer.REPO, installer.STATE, installer.LIB, installer.CONFIG)
    sudoers = rendered["/etc/sudoers.d/ozon-pack-v2-updater"]
    assert "*" not in sudoers and "/bin/sh" not in sudoers and "git" not in sudoers
    assert sudoers.count("/usr/bin/systemctl") == 3
    for name, content in rendered.items():
        if name.endswith(".service"):
            assert "User=ozon-v2" in content and "-I /usr/local/lib/ozon-pack-v2/launch.py" in content
        if name.endswith("30-updates.conf"):
            assert "User=ozon-v2-app" in content and "NoNewPrivileges=true" in content
            assert "ReadWritePaths=/var/lib/ozon-pack-v2/update/requests" in content
            assert "InaccessiblePaths=/var/lib/ozon-pack-v2/private /opt/ozon-pack-v2/.git" in content
        assert "/opt/ozon-pack/" not in content
    assert "PathChanged=" in rendered["/etc/systemd/system/ozon-pack-v2-update.path"]
    original = 'PACK_V2_SECRET_KEY="synthetic-secret"\nPACK_V2_UPDATES_ENABLED=false\n'
    updated = installer.environment(original)
    assert 'PACK_V2_SECRET_KEY="synthetic-secret"' in updated
    assert updated.count("PACK_V2_UPDATES_ENABLED=") == 1 and "PACK_V2_UPDATES_ENABLED=true" in updated


def test_deny_unapproved_commit_before_any_build(history):
    runner = queued(history, failure="approval")
    runner.run("update")
    repo, directory, old, _, git = history
    assert not runner.prepared and not runner.services
    assert protocol.read(directory)["status"] == "failed"
    assert git("rev-parse", "HEAD") == old


def test_failed_restore_aborts_before_switch(history):
    repo, directory, old, commit, git = history
    git("reset", "--keep", commit)
    (repo / "v2/src/pack_v2/bootstrap/app.py").write_text('SCHEMA_REVISION = "0031_future_schema"\n')
    git("commit", "-am", "future schema")
    target = git("rev-parse", "HEAD")
    git("reset", "--keep", old)
    runner = queued((repo, directory, old, target, git), failure="backup")
    runner.run("update")
    state = protocol.read(directory)
    assert state["status"] == "failed" and not state["maintenance"]
    assert git("rev-parse", "HEAD") == old
    assert (repo / "v2/.venv").is_dir() and not (repo / "v2/.venv").is_symlink()
    assert runner.services[-1] == ("start", (WORKER,))


def test_release_requires_independent_pin_or_trusted_ssh_signature(history, tmp_path, monkeypatch):
    import shutil

    from pack_v2.modules.system_update import runner as runner_module

    repo, directory, old, target, git = history
    instance = Runner(repo, directory)
    trust = tmp_path / "trust"
    trust.mkdir()
    monkeypatch.setattr(runner_module, "TRUST", trust)
    with pytest.raises(UpdateError):
        instance.approved(old)
    pin = trust / "approved-commit"
    pin.write_text(target + "\n")
    if os.getuid() != 0:
        with pytest.raises(UpdateError):
            instance.approved(target)
    # Temporary trust files are owned by the test user. Keep all signature checks real.
    monkeypatch.setattr(instance, "trusted_file", lambda path: path.stat())
    instance.approved(target)
    with pytest.raises(UpdateError):
        instance.approved(old)
    if not shutil.which("ssh-keygen"):
        pytest.skip("SSH signing tools required")
    key = tmp_path / "signer"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    (trust / "allowed_signers").write_text('pack-v2 namespaces="git" ' + key.with_suffix(".pub").read_text())
    with pytest.raises(UpdateError):
        instance.approved(target)
    git("config", "gpg.format", "ssh")
    git("config", "user.signingkey", str(key))
    git("config", "commit.gpgsign", "true")
    # Once enrolled, a stale SHA cannot block a subsequent signed release.
    monkeypatch.setattr(SimulatedRunner, "approved", Runner.approved)
    monkeypatch.setattr(SimulatedRunner, "trusted_file", staticmethod(lambda path: path.stat()))
    for version in ("2.0.0a50", "2.0.0a51"):
        previous = git("rev-parse", "HEAD")
        (repo / "v2/src/pack_v2/__init__.py").write_text(f'__version__ = "{version}"\n')
        git("commit", "-am", version)
        signed = git("rev-parse", "HEAD")
        git("reset", "--keep", previous)
        runner = queued((repo, directory, previous, signed, git))
        runner.run("update")
        assert protocol.read(directory)["status"] == "succeeded"
        assert git("rev-parse", "HEAD") == signed
        assert pin.read_text().strip() == target

    other = tmp_path / "different-signer"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(other)], check=True)
    git("-c", f"user.signingkey={other}", "commit", "--allow-empty", "-m", "other signer")
    with pytest.raises(UpdateError):
        instance.approved(git("rev-parse", "HEAD"))
