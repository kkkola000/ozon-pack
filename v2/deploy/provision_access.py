"""One-time native split. Run a reviewed copy as root while both runtime units are stopped."""

import argparse
import json
import os
import pwd
import re
import secrets
import subprocess
import tempfile
from pathlib import Path

ENV = Path("/opt/ozon-pack-v2/v2/.env.v2")
PRIVATE = Path("/var/lib/ozon-pack-v2/private")
OWNER = "ozon_pack_v2"
RUNTIME = "ozon_pack_v2_app"


def grants(owner, runtime, database):
    # Called with fixed native identifiers or isolated test names.
    if not all(re.fullmatch("[a-z0-9_]+", v) for v in (owner, runtime, database)):
        raise ValueError("Некорректное имя роли или базы")
    return f"""
BEGIN;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE {database} TO {runtime};
GRANT USAGE ON SCHEMA pack_v2 TO {runtime};
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA pack_v2 TO {runtime};
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA pack_v2 TO {runtime};
ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA pack_v2 GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {runtime};
ALTER DEFAULT PRIVILEGES FOR ROLE {owner} IN SCHEMA pack_v2 GRANT USAGE, SELECT ON SEQUENCES TO {runtime};
REVOKE INSERT, UPDATE, DELETE ON pack_v2.alembic_version FROM {runtime};
COMMIT;
"""


def private_write(path, content, account):
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as target:
            target.write(content)
            target.flush()
            os.fsync(fd)
            os.fchown(fd, account.pw_uid, account.pw_gid)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def psql(port, statement):
    result = subprocess.run(
        [
            "runuser",
            "-u",
            "postgres",
            "--",
            "psql",
            "-X",
            "-qAt",
            "--no-password",
            "-v",
            "ON_ERROR_STOP=1",
            "-h",
            "/var/run/postgresql",
            "-p",
            port,
            "-d",
            OWNER,
        ],
        cwd="/",
        input=statement,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
    )
    return result.stdout.strip()


def preflight_state(base):
    # When upgrading from a81, the previous runner used the parent directory.
    # A fresh request directory must never mask a pending update or recovery lock.
    for state in (base / "update/requests/status.json", base / "update/status.json"):
        if not state.exists():
            continue
        if state.is_symlink() or state.stat().st_size > 131072:
            raise SystemExit("Проверьте состояние службы обновления v2")
        data = json.loads(state.read_bytes())
        if (
            not isinstance(data, dict)
            or data.get("protocol") != 1
            or data.get("status") not in ("idle", "succeeded", "failed")
            or data.get("maintenance")
            or not data.get("safe_to_resume", True)
        ):
            raise SystemExit("Сначала завершите обновление или восстановление v2")
        break


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--activate", action="store_true")
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("Запустите под root")
    account = pwd.getpwnam("ozon-v2")
    for unit in ("web", "worker", "update", "update-check"):
        result = subprocess.run(["systemctl", "is-active", "--quiet", f"ozon-pack-v2-{unit}.service"])
        if result.returncode not in (3, 4):
            raise SystemExit("Сначала остановите службы v2")
    if any(path.is_symlink() for path in (ENV, PRIVATE.parent, PRIVATE)):
        raise SystemExit("Проверьте пути к файлам v2")
    preflight_state(PRIVATE.parent)
    original = ENV.read_text()
    urls = re.findall(r"^PACK_V2_DATABASE_URL=(.*)$", original, re.M)
    match = (
        re.fullmatch(
            r"postgresql\+psycopg://ozon_pack_v2:[a-zA-Z0-9_-]{32,}@127\.0\.0\.1:(\d{1,5})/ozon_pack_v2",
            urls[0],
        )
        if len(urls) == 1
        else None
    )
    if not match:
        raise SystemExit("Нужна исходная нативная конфигурация v2 без переопределений")
    port = match[1]
    staged = PRIVATE / "runtime.url"
    owner = PRIVATE / "migration.url"
    if args.activate:
        if owner.read_text().strip() != urls[0]:
            raise SystemExit("Конфигурация изменилась")
        new = staged.read_text().strip()
        if not re.fullmatch(
            r"postgresql\+psycopg://ozon_pack_v2_app:[a-zA-Z0-9_-]{32,}@127\.0\.0\.1:"
            + port
            + "/ozon_pack_v2",
            new,
        ):
            raise SystemExit("Проверьте подготовленный адрес")
        psql(port, grants(OWNER, RUNTIME, OWNER))
        private_write(
            ENV, original.replace("PACK_V2_DATABASE_URL=" + urls[0], "PACK_V2_DATABASE_URL=" + new), account
        )
        print("Рабочая роль включена. Проверьте доступ перед запуском служб.")
        return
    if (
        psql(
            port,
            "SELECT (current_database()='ozon_pack_v2' AND pg_get_userbyid(datdba)='ozon_pack_v2' AND NOT EXISTS (SELECT FROM pg_roles WHERE rolname='ozon_pack_v2_app') AND NOT EXISTS (SELECT FROM pg_database WHERE datname='ozon_pack_v2_verify'))::int FROM pg_database WHERE datname=current_database();",
        )
        != "1"
    ):
        raise SystemExit("Роль или проверочная база уже существует либо владелец базы отличается")
    PRIVATE.parent.mkdir(exist_ok=True, mode=0o750)
    os.chown(PRIVATE.parent, 0, account.pw_gid)
    PRIVATE.parent.chmod(0o750)
    PRIVATE.mkdir(exist_ok=True, mode=0o700)
    if staged.exists() or owner.exists():
        raise SystemExit("Файлы уже подготовлены. Перезапись запрещена")
    os.chown(PRIVATE, account.pw_uid, account.pw_gid)
    PRIVATE.chmod(0o700)
    password = secrets.token_urlsafe(36)
    private_write(owner, urls[0] + "\n", account)
    private_write(staged, f"postgresql+psycopg://{RUNTIME}:{password}@127.0.0.1:{port}/{OWNER}\n", account)
    psql(
        port,
        f"""
SET password_encryption='scram-sha-256';
CREATE ROLE {RUNTIME} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '{password}';
CREATE DATABASE {OWNER}_verify OWNER {OWNER} TEMPLATE template0;
REVOKE ALL ON DATABASE {OWNER}_verify FROM PUBLIC;
""",
    )
    print("Роли подготовлены. Рабочая конфигурация сохранена.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit(
            "Настройка ролей прервана. Проверьте PostgreSQL и закрытые файлы, не удаляйте существующие данные"
        ) from None
