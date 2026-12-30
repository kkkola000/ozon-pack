"""Exercise native installation and failure paths without privileges or server mutations."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

INSTALLER = Path(__file__).resolve().parents[1] / "deploy" / "install.sh"
BOOTSTRAP = r"""
source "$1"
v2_commit=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
v2_access_helper="$TEST_ROOT/ozon-pack-v2-access.mock.py"
touch "$v2_access_helper"
if [[ $CASE == panel_only ]]; then v2_panel_only=1; fi
if [[ $CASE == domain ]]; then v2_domain=panel.example.org; fi
v2_checkout="$TEST_ROOT/checkout"
v2_app="$v2_checkout/v2"
v2_units_dir="$TEST_ROOT/units"
v2_trust_dir="$TEST_ROOT/trust"
v2_runtime_dir="$TEST_ROOT/runtime"
record() { printf '%s\n' "$*" >> "$TEST_ROOT/trace"; }
v2_install_updater() { record setup-updater; }
v2_require_root() { :; }
git() {
    record git "$@"
    if [[ $1 == clone ]]; then mkdir -p "${@: -1}/v2"; fi
    if [[ $* == *"show "*":v2/deploy/release_signers" ]]; then
        if [[ $CASE == wrong_key ]]; then echo "unexpected"; else cat "$TEST_SIGNERS"; fi
    fi
    if [[ $* == *"cat-file commit"* && $CASE != unsigned ]]; then echo "gpgsig -----BEGIN SSH SIGNATURE-----"; fi
    if [[ $* == *"verify-commit"* && $CASE == invalid_signature ]]; then return 1; fi
    if [[ $* == *rev-parse* && $CASE != bad_sha ]]; then echo "$v2_commit"; fi
}
command() {
    if [[ $CASE == missing_python && $1 == -v && $2 == python3* ]]; then return 1; fi
    if [[ $1 == -v && $2 == nginx ]]; then return 0; fi
    builtin command "$@"
}
v2_fake_python() {
    local v2_name=$1
    shift
    record "$v2_name" "$@"
    if [[ $1 == -I ]]; then shift; fi
    if [[ $1 == -c ]]; then
        case "$CASE:$v2_name" in
            unsupported_python:*|fallback:python3|only_313:python3|only_313:python3.14|only_312:python3|only_312:python3.14|only_312:python3.13)
                return 1 ;;
        esac
    fi
    if [[ $1 == -m ]]; then
        mkdir -p .venv/bin
        cp -p "$TEST_ROOT/python-stub" .venv/bin/python
    fi
    if [[ $1 == *ozon-pack-v2-access.*.py ]]; then
        if [[ ( $CASE == cert_error || $CASE == configure_local_error ) && $* == *--setup-https* ]]; then return 1; fi
        if [[ $* == *--domain* ]]; then echo panel.example.org; return; fi
        if [[ $CASE == ip_error ]]; then echo 'synthetic address error' >&2; return 1; fi
        printf '%s\n' 203.0.113.10
    fi
}
python3() { v2_fake_python python3 "$@"; }
python3.14() { v2_fake_python python3.14 "$@"; }
python3.13() { v2_fake_python python3.13 "$@"; }
python3.12() { v2_fake_python python3.12 "$@"; }
docker() { record docker "$@"; return 99; }
apt-get() {
    record apt-get "$@"
    if [[ $CASE == packages_error && $1 == install ]]; then echo 'synthetic package error' >&2; return 1; fi
}
pg_lsclusters() {
    record pg_lsclusters "$@"
    [[ $CASE != clusters_error ]] || return 1
    if [[ $CASE == no_cluster ]]; then echo '15 main 5432 online postgres /unused /unused'; return; fi
    if [[ $CASE == multiple_clusters ]]; then echo '17 main 5432 online postgres /unused /unused'; fi
    if [[ $CASE == cluster_down || $CASE == cluster_start_error ]]; then
        echo '18 main 5432 down postgres /unused /unused'
    elif [[ $CASE == multiple_clusters ]]; then
        echo '18 main 5433 online postgres /unused /unused'
    elif [[ $CASE == standby ]]; then
        echo '18 main 5432 online,recovery postgres /unused /unused'
    else
        echo '18 main 5432 online postgres /unused /unused'
    fi
}
pg_ctlcluster() {
    record pg_ctlcluster "$@"
    if [[ $CASE == cluster_start_error ]]; then echo 'synthetic cluster error' >&2; return 1; fi
}
runuser() {
    record runuser "$@"
    if [[ $* == *'SHOW server_version_num'* ]]; then
        [[ $CASE != connection_error ]] || return 1
        if [[ $CASE == old_server ]]; then echo 150000; else echo 180000; fi
    elif [[ $* == *'FROM pg_roles'* ]]; then
        [[ $CASE != db_read_error ]] || return 1
        if [[ $CASE == db_exists ]]; then echo 1; else echo 0; fi
    else
        cat >/dev/null
        [[ $CASE != db_create_error ]] || return 1
    fi
}
ss() {
    record ss "$@"
    [[ $CASE != ports_error ]] || return 1
    if [[ $CASE == ports ]]; then printf '%s\n' 'LISTEN 0 128 127.0.0.1:8001'; fi
}
systemctl() {
    record systemctl "$@"
    if [[ $1 == list-unit-files || $1 == list-units ]]; then
        if [[ $CASE == units_error || $CASE == loaded_units_error && $1 == list-units ]]; then
            echo 'synthetic systemd bus error' >&2
            return 1
        fi
        # Real systemctl returns 1 when a service glob finds no matches.
        [[ $* != *'ozon-pack-v2-*.service'* ]] || return 1
        printf '%s\n' 'ssh.service enabled enabled'
        if [[ $CASE == "$1" ]]; then printf '%s\n' 'ozon-pack-v2-web.service enabled'; fi
        if [[ $CASE == loaded_failed && $1 == list-units ]]; then
            printf '%s\n' 'ozon-pack-v2-worker.service loaded failed failed synthetic'
        fi
    fi
}
id() {
    record id "$@"
    if [[ $1 == -gn ]]; then printf '%s\n' ozon-v2; else return 1; fi
}
useradd() { record useradd "$@"; }
chown() { record chown "$@"; }
chmod() {
    record chmod "$@"
    if [[ $* == *".signers."* ]]; then command chmod "$@"; fi
}
ufw() {
    record ufw "$@"
    if [[ $1 == status ]]; then
        case "$CASE" in
            firewall_active) echo 'Status: active' ;;
            firewall_old) printf '%s\n' 'Status: active' '8001/tcp    ALLOW IN    Anywhere' ;;
            firewall_restricted) printf '%s\n' 'Status: active' '8001/tcp    ALLOW IN    10.0.0.4' ;;
            *) echo 'Status: inactive' ;;
        esac
    fi
}
curl() {
    record curl "$@"
    [[ $CASE != ready_error || $* != *127.0.0.1:8001/readyz* ]] || return 22
}
if [[ $CASE == configure || $CASE == configure_local* ]]; then
    v2_configure_access
else
    v2_preflight
    v2_install
fi
"""
PYTHON_STUB = r"""#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "python $*" >> "$TEST_ROOT/trace"
if [[ $1 == -I ]]; then shift; fi
if [[ $* == *generate-env* ]]; then
    printf '%s\n' 'synthetic-test-only' > .env.v2
fi
if [[ $CASE == migration_error && $* == *' migrate' ]]; then exit 2; fi
if [[ $* == *native_database.py* ]]; then printf '%s\n' 'SELECT 1;'; fi
if [[ $1 == *ozon-pack-v2-access.*.py ]]; then printf '%s\n' 203.0.113.10; fi
"""


def run_installer(tmp_path, case="ok"):
    for directory in ("units", "runtime", "legacy", "trust"):
        (tmp_path / directory).mkdir(exist_ok=True)
    (tmp_path / "trust").chmod(0o755)
    (tmp_path / "legacy" / "data.sqlite").write_bytes(b"legacy-data-must-survive")
    stub = tmp_path / "python-stub"
    stub.write_text(PYTHON_STUB)
    stub.chmod(0o700)
    if case == "existing_trust":
        (tmp_path / "trust/allowed_signers").write_text("original")
    if case == "checkout":
        (tmp_path / "checkout").mkdir()
    if case in ("configure", "configure_local", "configure_local_error"):
        app = tmp_path / "checkout" / "v2"
        (app / ".venv" / "bin").mkdir(parents=True)
        (app / ".venv" / "bin" / "python").write_text(PYTHON_STUB)
        (app / ".venv" / "bin" / "python").chmod(0o700)
        (app / ".env.v2").write_text("old-secrets-must-stay\n")
        if case.startswith("configure_local"):
            (app / ".env.v2").write_text('PACK_V2_ALLOWED_HOSTS=["127.0.0.1"]\n')
        (tmp_path / "units" / "ozon-pack-v2-web.service").write_text("old-unit-must-stay\n")
    env = {key: value for key, value in os.environ.items() if not key.startswith("PACK_V2_")}
    if case == "inherited_config":
        env["PACK_V2_DATABASE_URL"] = "postgresql+psycopg://unused/another_database"
    result = subprocess.run(
        ["bash", "-c", BOOTSTRAP, "installer-test", str(INSTALLER)],
        cwd=tmp_path,
        env={
            **env,
            "TEST_ROOT": str(tmp_path),
            "TEST_SIGNERS": str(INSTALLER.with_name("release_signers")),
            "CASE": case,
            "COMPOSE_FILE": "/not-the-v2/compose.yaml",
            "COMPOSE_PROJECT_NAME": "legacy-panel",
        },
        text=True,
        capture_output=True,
        timeout=15,
    )
    trace = (tmp_path / "trace").read_text() if (tmp_path / "trace").exists() else ""
    assert (tmp_path / "legacy" / "data.sqlite").read_bytes() == b"legacy-data-must-survive"
    return result, trace


def test_installer_shell_syntax():
    subprocess.run(["bash", "-n", str(INSTALLER)], check=True)


def test_sourcing_installer_does_not_execute_installation():
    result = subprocess.run(
        ["bash", "-c", 'source "$1"', "source-test", str(INSTALLER)],
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0
    assert not result.stdout and not result.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="The caller is already root")
def test_root_is_required_for_installation():
    result = subprocess.run(
        ["bash", "-c", 'source "$1"; v2_require_root', "root-test", str(INSTALLER)],
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert "root" in result.stderr


@pytest.mark.parametrize(
    "case",
    [
        "checkout",
        "ports",
        "list-unit-files",
        "list-units",
        "ports_error",
        "units_error",
        "loaded_units_error",
        "loaded_failed",
        "inherited_config",
        "missing_python",
        "unsupported_python",
        "packages_error",
        "clusters_error",
        "no_cluster",
        "old_server",
        "standby",
        "cluster_start_error",
        "connection_error",
        "db_exists",
        "db_read_error",
    ],
)
def test_existing_data_or_unreadable_preflight_stops_before_installation(tmp_path, case):
    result, trace = run_installer(tmp_path, case)
    assert result.returncode != 0, result.stdout
    assert result.stderr
    assert "git clone" not in trace
    assert "docker " not in trace
    assert not list((tmp_path / "units").iterdir())


@pytest.mark.parametrize(
    "case", ["bad_sha", "ip_error", "unsigned", "wrong_key", "invalid_signature", "existing_trust"]
)
def test_preflight_after_fetch_stops_before_execution(tmp_path, case):
    result, trace = run_installer(tmp_path, case)
    assert result.returncode != 0
    assert "pip install" not in trace and "generate-env" not in trace
    if case == "existing_trust":
        assert (tmp_path / "trust/allowed_signers").read_text() == "original"
    else:
        assert not (tmp_path / "trust/allowed_signers").exists()
    if case == "bad_sha":
        assert "ozon-pack-v2-access" not in trace


def test_installation_creates_separate_web_and_worker_services(tmp_path):
    result, trace = run_installer(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "--branch main" in trace
    assert trace.index("verify-commit") < trace.index("ozon-pack-v2-access")
    signers = tmp_path / "trust/allowed_signers"
    assert signers.read_bytes() == INSTALLER.with_name("release_signers").read_bytes()
    assert signers.stat().st_mode & 0o777 == 0o644
    assert "--require-hashes --only-binary=:all:" in trace and "--no-build-isolation" in trace
    assert "apt-get install -y --no-install-recommends python3 python3-venv" in trace
    assert "postgresql postgresql-client" in trace
    assert "generate-env --native-postgres --database-port 5432" in trace
    assert "--host=/var/run/postgresql --port=5432 --username=postgres --dbname=postgres" in trace
    assert "native_database.py --env-file .env.v2" in trace
    assert "setup-updater" in trace
    assert "docker" not in trace
    assert "ozon-pack-v2-*.service" not in trace
    assert "--no-pager --plain" in trace
    assert "synthetic-test-only" not in trace + result.stdout + result.stderr
    assert trace.index(" generate-env") < trace.index(" migrate") < trace.index(" create-owner")
    assert trace.index(" migrate") < trace.index("systemctl enable")
    assert "--login admin" in trace
    assert "useradd --system --user-group" in trace
    assert (
        "systemctl enable --now postgresql.service ozon-pack-v2-web.service ozon-pack-v2-worker.service"
        in trace
    )
    assert "/opt/ozon-pack/" not in trace
    env = tmp_path / "checkout" / "v2" / ".env.v2"
    assert env.stat().st_mode & 0o777 == 0o600
    for part in ("web", "worker"):
        unit = (tmp_path / "units" / f"ozon-pack-v2-{part}.service").read_text()
        assert "User=ozon-v2\nGroup=ozon-v2" in unit
        assert f"WorkingDirectory={tmp_path}/checkout/v2" in unit
        assert f"--env-file {tmp_path}/checkout/v2/.env.v2" in unit
        assert "NoNewPrivileges=true" in unit
        assert "WantedBy=multi-user.target" in unit
        assert "After=network-online.target postgresql.service" in unit
        assert "docker" not in unit
        if part == "web":
            assert "--host 127.0.0.1 --port 8001 --proxy-headers --forwarded-allow-ips 127.0.0.1" in unit
        else:
            assert " worker\n" in unit
    assert "v2 установлена" in result.stdout
    assert "https://203.0.113.10" in result.stdout
    assert "--env-file .env.v2 --ip 203.0.113.10" in trace
    assert f"python3 -I {tmp_path}/ozon-pack-v2-access." in trace
    assert f"python -I {tmp_path}/ozon-pack-v2-access." in trace
    assert "--connect-to 203.0.113.10:443:127.0.0.1:443 https://203.0.113.10/login" in trace


@pytest.mark.parametrize(
    ("case", "python"),
    [("ok", "python3"), ("fallback", "python3.14"), ("only_313", "python3.13"), ("only_312", "python3.12")],
)
def test_venv_uses_the_first_supported_available_python(tmp_path, case, python):
    result, trace = run_installer(tmp_path, case)
    assert result.returncode == 0, result.stderr
    assert f"{python} -m venv .venv" in trace
    assert trace.count(" -m venv .venv") == 1


def test_failed_migration_never_starts_services(tmp_path):
    result, trace = run_installer(tmp_path, "migration_error")
    assert result.returncode != 0
    assert "create-owner" not in trace
    assert "systemctl enable" not in trace
    assert not list((tmp_path / "units").iterdir())


def test_failed_database_creation_never_runs_migrations_or_starts_app(tmp_path):
    result, trace = run_installer(tmp_path, "db_create_error")
    assert result.returncode != 0
    assert " migrate" not in trace and "systemctl enable" not in trace


def test_native_database_uses_the_selected_cluster_port(tmp_path):
    result, trace = run_installer(tmp_path, "multiple_clusters")
    assert result.returncode == 0, result.stderr
    assert "--port=5433" in trace
    assert "--database-port 5433" in trace


def test_stopped_main_cluster_is_started_without_restarting_others(tmp_path):
    result, trace = run_installer(tmp_path, "cluster_down")
    assert result.returncode == 0, result.stderr
    assert "pg_ctlcluster 18 main start" in trace
    assert "restart" not in trace


def test_failed_readiness_is_not_reported_as_success(tmp_path):
    result, _ = run_installer(tmp_path, "ready_error")
    assert result.returncode != 0
    assert "v2 установлена" not in result.stdout


def test_active_ufw_allows_acme_and_https_only(tmp_path):
    result, trace = run_installer(tmp_path, "firewall_active")
    assert result.returncode == 0, result.stderr
    assert "ufw allow 8001/tcp" not in trace
    assert "ufw allow 80/tcp" in trace and "ufw allow 443/tcp" in trace
    assert "ufw enable" not in trace and "ufw reset" not in trace


def test_existing_installation_access_does_not_reinstall_or_reset_data(tmp_path):
    result, trace = run_installer(tmp_path, "configure")
    assert result.returncode == 0, result.stderr
    assert "git " not in trace and "apt-get" not in trace
    assert "migrate" not in trace and "generate-env" not in trace and "create-owner" not in trace
    assert trace.index("systemctl stop ozon-pack-v2-web.service") < trace.index("--setup-https")
    assert trace.index("--setup-https") < trace.index("systemctl restart ozon-pack-v2-web.service")
    assert "worker.service" not in trace
    assert (tmp_path / "checkout" / "v2" / ".env.v2").read_text() == "old-secrets-must-stay\n"
    assert (tmp_path / "units" / "ozon-pack-v2-web.service").read_text() == "old-unit-must-stay\n"
    override = (tmp_path / "units" / "ozon-pack-v2-web.service.d" / "20-public-access.conf").read_text()
    assert "ExecStart=\nExecStart=" in override
    assert "--host 127.0.0.1 --port 8001 --proxy-headers --forwarded-allow-ips 127.0.0.1" in override
    assert "https://203.0.113.10" in result.stdout


@pytest.mark.skipif(shutil.which("systemctl") is None, reason="A real systemctl client is required")
@pytest.mark.parametrize("existing_v2", [False, True])
def test_service_check_with_real_systemctl_offline_unit_files(tmp_path, existing_v2):
    root = tmp_path / "systemd-root"
    units = root / "etc" / "systemd" / "system"
    units.mkdir(parents=True)
    unit_text = "[Unit]\nDescription=Installer regression test\n[Service]\nExecStart=/bin/true\n"
    (units / "ssh.service").write_text(unit_text)
    if existing_v2:
        (units / "ozon-pack-v2-web.service").write_text(unit_text)
    # --root exercises the real unit-file query without touching PID 1 or host services.
    check = r"""
source "$1"
systemctl() {
    if [[ $1 == list-unit-files ]]; then
        "$SYSTEMCTL_BIN" --root "$UNIT_TEST_ROOT" "$@"
    else
        printf '%s\n' 'ssh.service loaded active running synthetic'
    fi
}
v2_check_services
"""
    result = subprocess.run(
        ["bash", "-c", check, "real-systemctl-test", str(INSTALLER)],
        env={
            **os.environ,
            "SYSTEMCTL_BIN": shutil.which("systemctl"),
            "UNIT_TEST_ROOT": str(root),
            "SYSTEMD_COLORS": "1",
            "SYSTEMD_URLIFY": "1",
        },
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert (result.returncode != 0) == existing_v2, result.stderr
    if existing_v2:
        assert "уже существуют" in result.stderr
        assert "ozon-pack-v2-web.service" in result.stderr
    else:
        assert not result.stderr


def test_failed_acme_challenge_allows_a_retry_before_database_creation(tmp_path):
    result, trace = run_installer(tmp_path, "cert_error")
    assert result.returncode != 0 and "HTTPS не настроен" in result.stderr
    assert "--ip 203.0.113.10 --setup-https" in trace
    assert "generate-env" not in trace and "native_database.py" not in trace
    assert not list(tmp_path.glob("checkout*"))
    assert not list((tmp_path / "units").iterdir())
    assert run_installer(tmp_path)[0].returncode == 0


def test_domain_controls_certificate_application_and_login_check(tmp_path):
    result, trace = run_installer(tmp_path, "domain")
    assert result.returncode == 0, result.stderr
    assert "--domain panel.example.org --setup-https" in trace
    assert "--env-file .env.v2 --domain panel.example.org" in trace
    assert "--connect-to panel.example.org:443:127.0.0.1:443 https://panel.example.org/login" in trace
    assert "https://panel.example.org" in result.stdout
    assert "203.0.113.10" not in result.stdout + trace


def test_endpoints_are_mutually_exclusive():
    result = subprocess.run(
        ["bash", str(INSTALLER), "--domain", "panel.example.org", "--public-ip", "8.8.8.8"],
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode != 0 and "только один" in result.stderr


@pytest.mark.parametrize("case,remove", [("firewall_old", True), ("firewall_restricted", False)])
def test_only_the_previous_global_http_rule_is_removed(tmp_path, case, remove):
    result, trace = run_installer(tmp_path, case)
    assert result.returncode == 0, result.stderr
    assert ("ufw --force delete allow 8001/tcp" in trace) is remove


def test_interactive_endpoint_prompt_uses_controlling_terminal_with_piped_stdin():
    import pty
    import select

    # Keep the installer script input separate from the SSH user's terminal.
    pid, master = pty.fork()
    if pid == 0:
        os.execlp(
            "bash",
            "bash",
            "-c",
            'source "$1"; v2_choose_endpoint </dev/null; printf "chosen=[%s]" "$v2_domain"',
            "tty-test",
            str(INSTALLER),
        )
    try:
        assert select.select([master], [], [], 5)[0]
        assert "Домен панели" in os.read(master, 4096).decode()
        os.write(master, b"pack.example.org\n")
        output = b""
        while b"chosen=" not in output:
            assert select.select([master], [], [], 5)[0]
            output += os.read(master, 4096)
        assert b"chosen=[pack.example.org]" in output
    finally:
        os.close(master)
        os.waitpid(pid, 0)


def test_no_terminal_never_silently_selects_an_ip():
    result = subprocess.run(
        ["bash", "-c", 'source "$1"; v2_choose_endpoint', "no-tty", str(INSTALLER)],
        input="ignored.example.org\n",
        text=True,
        capture_output=True,
        start_new_session=True,
        timeout=5,
    )
    assert result.returncode and "--domain" in result.stderr and "--public-ip" in result.stderr


def test_panel_only_skips_network_provisioning(tmp_path):
    result, trace = run_installer(tmp_path, "panel_only")
    assert result.returncode == 0, result.stderr
    for step in (
        "verify-commit",
        "--env-file .env.v2 --local-only",
        "migrate",
        "create-owner",
        "setup-updater",
        "/readyz",
    ):
        assert step in trace
    for step in ("nginx", "ufw", "--setup-https", "--connect-to", "--domain", "--ip "):
        assert step not in trace
    assert "setup-https.sh" in result.stdout


def test_https_from_loopback_keeps_web_running_during_acme(tmp_path):
    result, trace = run_installer(tmp_path, "configure_local")
    assert result.returncode == 0, result.stderr
    assert "systemctl stop" not in trace
    assert trace.index("--setup-https") < trace.index("systemctl restart ozon-pack-v2-web.service")
    assert "create-owner" not in trace and "migrate" not in trace


@pytest.mark.parametrize("script,flag", [("install-panel.sh", "--domain"), ("setup-https.sh", "--commit")])
def test_split_installers_reject_other_stage_options(script, flag):
    entry = INSTALLER.with_name(script)
    subprocess.run(["bash", "-n", str(entry)], check=True)
    assert subprocess.run(["bash", str(entry), flag, "example.org"]).returncode == 2


def test_failed_https_after_local_install_can_be_retried(tmp_path):
    result, trace = run_installer(tmp_path, "configure_local_error")
    assert result.returncode and "--setup-https" in trace
    assert "systemctl stop" not in trace and "systemctl restart" not in trace
    assert "--env-file" not in trace and "generate-env" not in trace
