"""Install a root-owned launcher and fixed systemd path units, never a root web app."""

import argparse
import fcntl
import grp
import json
import os
import pwd
import re
import subprocess
import tempfile
from pathlib import Path

REPO = Path("/opt/ozon-pack-v2")
BASE = Path("/var/lib/ozon-pack-v2")
STATE = BASE / "update/requests"
RELEASES = BASE / "update/releases"
PRIVATE = BASE / "private"
RUNTIME = "ozon-v2-app"
LIB = Path("/usr/local/lib/ozon-pack-v2")
CONFIG = Path("/etc/ozon-pack-v2/update.json")
USER = "ozon-v2"
BRANCH = "refactor/modular-architecture"
REMOTE = "https://github.com/kkkola000/ozon-pack.git"


def files(repo, state, library, config):
    result = {}
    for action in ("check", "update"):
        name = "ozon-pack-v2-update" + ("-check" if action == "check" else "")
        result[f"/etc/systemd/system/{name}.path"] = f"""[Unit]
Description=Ozon Pack v2 {action} request
StartLimitIntervalSec=0
[Path]
PathChanged={state}/{action}-request.json
Unit={name}.service
[Install]
WantedBy=multi-user.target
"""
        result[f"/etc/systemd/system/{name}.service"] = f"""[Unit]
Description=Ozon Pack v2 {action}
StartLimitIntervalSec=0
After=network-online.target postgresql.service
Wants=network-online.target
[Service]
Type=oneshot
User={USER}
Group={USER}
ExecStart=/usr/bin/python3 -I {library}/launch.py --config {config} {action}
WorkingDirectory={repo}
TimeoutStartSec=60min
UMask=0027
Environment=PATH=/usr/sbin:/usr/bin:/sbin:/bin GIT_TERMINAL_PROMPT=0 PYTHONUNBUFFERED=1
NoNewPrivileges=false
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths={repo} {state} {RELEASES} {PRIVATE}
"""
    for part in ("web", "worker"):
        result[f"/etc/systemd/system/ozon-pack-v2-{part}.service.d/30-updates.conf"] = f"""[Service]
User={RUNTIME}
Group={USER}
UMask=0007
ProtectSystem=strict
NoNewPrivileges=true
ReadWritePaths=
ReadWritePaths={state}
InaccessiblePaths={PRIVATE} {repo}/.git
"""
    result["/etc/sudoers.d/ozon-pack-v2-updater"] = (
        f"{USER} ALL=(root) NOPASSWD: /usr/bin/systemctl stop ozon-pack-v2-web.service ozon-pack-v2-worker.service, "
        "/usr/bin/systemctl start ozon-pack-v2-web.service, /usr/bin/systemctl start ozon-pack-v2-worker.service\n"
    )
    return result


def write(path, body, mode=0o644, owner=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as output:
            output.write(body)
            output.flush()
            os.fsync(output.fileno())
            os.fchmod(output.fileno(), mode)
            if owner:
                os.fchown(output.fileno(), *owner)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def environment(text):
    values = {"PACK_V2_UPDATES_ENABLED": "true", "PACK_V2_UPDATES_STATE_DIR": str(STATE)}
    lines = []
    for line in text.splitlines(keepends=True):
        match = re.match(r"^\s*(?:export\s+)?(PACK_V2_UPDATES_ENABLED|PACK_V2_UPDATES_STATE_DIR)\s*=", line)
        if not match:
            lines.append(line)
    return "".join(lines).rstrip("\n") + "\n" + "".join(f"{key}={value}\n" for key, value in values.items())


def execute(args, message):
    try:
        subprocess.run(
            args,
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise SystemExit(message) from error


def main(argv=None):
    parser = argparse.ArgumentParser(description="Установка обновления v2 из настроек")
    parser.add_argument("--no-restart", action="store_true")
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        raise SystemExit("Запустите установку через sudo")
    app, source = REPO / "v2", REPO / "v2/src/pack_v2/modules/system_update"
    env = app / ".env.v2"
    if (
        not (REPO / ".git").is_dir()
        or not (app / ".venv/bin/python").exists()
        or not env.is_file()
        or env.is_symlink()
    ):
        raise SystemExit("Не найдена отдельная нативная v2 в /opt/ozon-pack-v2")
    account = pwd.getpwnam(USER)
    group = grp.getgrnam(USER)
    if not Path("/usr/sbin/visudo").exists():
        execute(["apt-get", "update", "-qq"], "Не удалось подготовить установку sudo")
        execute(["apt-get", "install", "-y", "--no-install-recommends", "sudo"], "Не удалось установить sudo")
    execute(
        [
            "runuser",
            "-u",
            USER,
            "--",
            str(app / ".venv/bin/python"),
            "-c",
            "from pack_v2.modules.system_update.public import Updates; from pack_v2.infrastructure.config import Settings; assert 'updates_enabled' in Settings.model_fields",
        ],
        "Сначала обновите код и установленный пакет v2 до версии с поддержкой обновления",
    )
    try:
        preflight = subprocess.run(
            [
                "runuser",
                "-u",
                USER,
                "--",
                str(app / ".venv/bin/python"),
                "-m",
                "pack_v2",
                "--env-file",
                str(env),
                "update-preflight",
            ],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        active = json.loads(preflight.stdout)["active_assemblies"]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
        raise SystemExit("Не удалось проверить активные сборки. Настройка службы остановлена") from error
    if active:
        raise SystemExit("Завершите или отмените активные сборки и повторите настройку службы обновления")
    if not (PRIVATE / "migration.url").is_file() or "://ozon_pack_v2_app:" not in env.read_text():
        raise SystemExit(
            "Проверьте настройку рабочей роли PostgreSQL и файла migration.url. Их создаёт установщик v2."
        )
    try:
        pwd.getpwnam(RUNTIME)
    except KeyError:
        execute(
            [
                "useradd",
                "--system",
                "--no-create-home",
                "--gid",
                USER,
                "--home-dir",
                "/nonexistent",
                "--shell",
                "/usr/sbin/nologin",
                RUNTIME,
            ],
            "Не удалось создать пользователя рабочих служб",
        )
    if any(p.is_symlink() for p in (BASE, STATE.parent, STATE, RELEASES, PRIVATE)) or any(
        (STATE / name).is_symlink()
        for name in (
            "runner.lock",
            "request.lock",
            "runtime.lock",
            "status.json",
            "releases",
            "check-request.json",
            "update-request.json",
        )
    ):
        raise SystemExit("Каталог состояния обновления содержит неподдерживаемые ссылки")
    for parent in (BASE, STATE.parent):
        parent.mkdir(exist_ok=True)
        os.chown(parent, 0, group.gr_gid)
        os.chmod(parent, 0o750)
    STATE.mkdir(exist_ok=True, mode=0o770)
    os.chown(STATE, account.pw_uid, group.gr_gid)
    os.chmod(STATE, 0o2770)
    with (STATE / "runner.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Дождитесь завершения текущего обновления") from None
        RELEASES.mkdir(exist_ok=True, mode=0o750)
        os.chown(RELEASES, account.pw_uid, group.gr_gid)
        # Only runtime files are group-readable. Never expose .git or the migration URL.
        venv = (app / ".venv").resolve()
        if venv != app / ".venv" and not venv.is_relative_to(RELEASES):
            raise SystemExit("Проверьте путь .venv перед настройкой")
        execute(
            ["runuser", "-u", USER, "--", "chmod", "g+rx", str(REPO), str(app), str(RELEASES)],
            "Не удалось разрешить запуск среды",
        )
        if venv.is_relative_to(RELEASES):
            execute(
                ["runuser", "-u", USER, "--", "chmod", "g+rx", str(venv.parent)], "Проверьте каталог выпуска"
            )
        execute(
            ["runuser", "-u", USER, "--", "chmod", "-R", "g+rX", str(venv), str(app / "src")],
            "Не удалось назначить права чтения среды",
        )
        for name in (
            "runner.lock",
            "request.lock",
            "runtime.lock",
            "check-request.json",
            "update-request.json",
        ):
            path = STATE / name
            if not path.exists():
                write(path, "{}\n", 0o600, (account.pw_uid, group.gr_gid))
            os.chown(path, account.pw_uid, group.gr_gid)
            os.chmod(path, 0o660)
        if not (STATE / "status.json").exists():
            write(
                STATE / "status.json",
                json.dumps(
                    {
                        "protocol": 1,
                        "status": "idle",
                        "maintenance": False,
                        "safe_to_resume": True,
                        "seen": [],
                        "log": [],
                    }
                ),
                0o600,
                (account.pw_uid, group.gr_gid),
            )
        os.chmod(STATE / "status.json", 0o660)
        package = LIB / "pack_updater"
        for directory in (LIB, package, CONFIG.parent):
            directory.mkdir(parents=True, exist_ok=True)
            directory.chmod(0o755)
        for name in ("__init__.py", "protocol.py", "runner.py"):
            write(package / name, (source / name).read_text())
        write(
            LIB / "launch.py",
            f"import sys\nsys.path.insert(0, {str(LIB)!r})\nfrom pack_updater.runner import main\nmain()\n",
        )
        write(
            CONFIG,
            json.dumps(
                {
                    "repo": str(REPO),
                    "state_dir": str(STATE),
                    "releases": str(RELEASES),
                    "branch": BRANCH,
                    "remote": REMOTE,
                }
            ),
            0o640,
            (0, group.gr_gid),
        )
        rendered = files(REPO, STATE, LIB, CONFIG)
        sudoers = Path("/etc/sudoers.d/ozon-pack-v2-updater")
        temporary = sudoers.with_suffix(".new")
        write(temporary, rendered[str(sudoers)], 0o440)
        try:
            execute(
                ["/usr/sbin/visudo", "-cf", str(temporary)],
                "Проверка ограниченных прав обновления не пройдена",
            )
            os.replace(temporary, sudoers)
        finally:
            temporary.unlink(missing_ok=True)
        for name, content in rendered.items():
            if name != str(sudoers):
                write(Path(name), content)
        write(env, environment(env.read_text()), 0o640, (account.pw_uid, group.gr_gid))
        execute(
            [
                "runuser",
                "-u",
                RUNTIME,
                "--",
                str(app / ".venv/bin/python"),
                "-m",
                "pack_v2",
                "--env-file",
                str(env),
                "check",
            ],
            "Рабочая служба не может прочитать конфигурацию или базу. Проверьте доступ",
        )
        execute(["systemctl", "daemon-reload"], "Не удалось перечитать службы systemd")
        execute(
            ["systemctl", "enable", "ozon-pack-v2-update.path", "ozon-pack-v2-update-check.path"],
            "Не удалось включить обработку запросов обновления",
        )
    execute(
        ["systemctl", "restart", "ozon-pack-v2-update.path", "ozon-pack-v2-update-check.path"],
        "Не удалось запустить обработчики запросов",
    )
    if not args.no_restart:
        execute(
            ["systemctl", "restart", "ozon-pack-v2-web.service", "ozon-pack-v2-worker.service"],
            "Служба настроена, но перезапуск v2 не подтверждён",
        )
    print("Обновление v2 из настроек установлено. Откройте Настройки → Обновление.")


if __name__ == "__main__":
    main()
