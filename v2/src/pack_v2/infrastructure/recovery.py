"""Native v2 only. The backup owner has no cluster administration privileges."""

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import psycopg
from cryptography.fernet import InvalidToken
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy.engine import make_url

from pack_v2.shared.errors import DomainError

from .crypto import SecretBox

PRIVATE = Path("/var/lib/ozon-pack-v2/private")
NATIVE = "ozon_pack_v2"
ENCRYPTED = {
    "credentials": ["account_secrets.ciphertext", "suppliers.link"],
    "orders": ["shipments.encrypted_delivery", "order_operations.encrypted_confirmation"],
    "marking": ["marking_units.encrypted_code"],
    "instances": [
        "instance_contexts.encrypted_snapshot",
        "unit_details.encrypted_values",
        "instance_submissions.encrypted_payload",
        "assembly_dispatches.encrypted_evidence",
    ],
    "documents": ["shipment_labels.encrypted_pdf", "sticker_searches.encrypted_filters"],
    "assembly": ["assembly_sessions.initial_code"],
    "printing": ["print_settings.encrypted_key", "print_jobs.encrypted_document"],
    "legacy": ["legacy_archive.encrypted_values"],
}


def migration_settings(settings):
    runtime = make_url(settings.database_url.get_secret_value())
    if runtime.database != NATIVE or runtime.username != NATIVE + "_app":
        return settings
    try:
        path = PRIVATE / "migration.url"
        if path.is_symlink() or path.stat().st_mode & 0o077:
            raise ValueError
        secret = path.read_text().strip()
        owner = make_url(secret)
        if (
            owner.username != NATIVE
            or not owner.password
            or owner.set(username=runtime.username, password=runtime.password) != runtime
        ):
            raise ValueError
    except (OSError, ValueError) as exc:
        raise DomainError("Проверьте отдельный файл доступа для миграций") from exc
    return settings.model_copy(update={"database_url": SecretStr(secret)})


def connect(url, database):
    return psycopg.connect(
        host=url.host,
        port=url.port or 5432,
        dbname=database,
        user=url.username,
        password=url.password,
        connect_timeout=5,
    )


def counts(connection):
    tables = connection.execute("SELECT tablename FROM pg_tables WHERE schemaname='pack_v2'").fetchall()
    return {
        name: connection.execute(
            sql.SQL("SELECT count(*) FROM pack_v2.{}").format(sql.Identifier(name))
        ).fetchone()[0]
        for (name,) in tables
    }


def verify_keys(connection, settings):
    columns = set(
        connection.execute(
            "SELECT table_name,column_name FROM information_schema.columns WHERE table_schema='pack_v2'"
        )
    )
    for purpose, fields in ENCRYPTED.items():
        box = SecretBox.for_purpose(settings, purpose)
        for field in fields:
            table, column = field.split(".")
            if (table, column) not in columns:
                continue
            with connection.cursor(name="key_check") as rows:
                rows.itersize = 8
                rows.execute(
                    sql.SQL("SELECT {c} FROM pack_v2.{t} WHERE {c} IS NOT NULL").format(
                        c=sql.Identifier(column), t=sql.Identifier(table)
                    )
                )
                for (value,) in rows:
                    box.open(value)


def verified_backup(settings, directory=PRIVATE):
    url = make_url(settings.database_url.get_secret_value())
    if (
        url.host != "127.0.0.1"
        or url.database != NATIVE
        or url.username != NATIVE
        or not url.password
        or url.query
    ):
        raise DomainError("Для автоматического восстановления нужна отдельная локальная база v2")
    return _restore_test(settings, url, directory)


def _restore_test(settings, url, directory):
    scratch = url.database + "_verify"
    archive = directory / (str(uuid4()) + ".partial")

    def run(command, database, *arguments):
        subprocess.run(
            [
                command,
                "--no-password",
                "--host",
                url.host,
                "--port",
                str(url.port or 5432),
                "--username",
                url.username,
                "--dbname",
                database,
                *arguments,
            ],
            env={"PATH": os.environ["PATH"], "PGPASSWORD": url.password or ""},
            check=True,
            timeout=600,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    try:
        if directory.is_symlink() or directory.stat().st_mode & 0o077:
            raise DomainError("Нужен закрытый каталог резервных копий с правами 0700")
        with connect(url, url.database) as live, connect(url, scratch) as check:
            check.autocommit = True
            if check.execute("SELECT current_database(),to_regnamespace('pack_v2')").fetchone() != (
                scratch,
                None,
            ):
                raise DomainError("Проверочная база занята. Существующие данные сохранены")
            expected = counts(live)
            revision = live.execute("SELECT version_num FROM pack_v2.alembic_version").fetchone()
            if not revision or not expected.get("users"):
                raise DomainError("Не удалось подтвердить исходную схему или пользователей")
            with archive.open("xb") as output:
                os.fchmod(output.fileno(), 0o600)
            run(
                "pg_dump",
                url.database,
                "--format=custom",
                "--no-owner",
                "--no-acl",
                "--enable-row-security",
                "--schema=pack_v2",
                "--file",
                str(archive),
            )
            run(
                "pg_restore",
                scratch,
                "--single-transaction",
                "--exit-on-error",
                "--no-owner",
                "--no-acl",
                str(archive),
            )
            try:
                with check.transaction():
                    if (
                        counts(check) != expected
                        or check.execute("SELECT version_num FROM pack_v2.alembic_version").fetchone()
                        != revision
                    ):
                        raise DomainError("Результат восстановления отличается от исходной базы")
                    verify_keys(check, settings)
            finally:
                # Only the schema we restored into the empty, dedicated verification database.
                check.execute("DROP SCHEMA pack_v2 CASCADE")
    except (OSError, subprocess.SubprocessError, psycopg.Error, InvalidToken) as exc:
        raise DomainError(
            "Проверка копии, восстановления или ключей не пройдена. Миграция остановлена"
        ) from exc
    finished = archive.with_suffix(".dump")
    archive.rename(finished)
    receipt = {"schema": revision[0], "time": time.time(), "hash": digest(finished)}
    finished.with_suffix(".verified").write_text(json.dumps(receipt))
    return finished


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def consume_receipt(copy_id, revision, directory=PRIVATE):
    """Single-use receipt between the stopped-services backup and migration."""
    marker = directory / (str(copy_id) + ".verified")
    try:
        receipt = json.loads(marker.read_text())
        if (
            receipt["schema"] != revision
            or not 0 <= time.time() - receipt["time"] < 1800
            or digest(marker.with_suffix(".dump")) != receipt["hash"]
        ):
            raise ValueError
        marker.unlink()
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise DomainError("Нет подтверждения восстановления актуальной копии") from error
