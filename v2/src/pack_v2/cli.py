import argparse
import getpass
import json
import logging
import os
import secrets
import signal
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from pack_v2.bootstrap.app import SCHEMA_REVISION
from pack_v2.bootstrap.models import load_models
from pack_v2.infrastructure.config import Settings, load_settings
from pack_v2.infrastructure.crypto import SecretBox
from pack_v2.infrastructure.database import Database
from pack_v2.infrastructure.error_events import database_fields, record_error
from pack_v2.infrastructure.jobs import Queue, enqueue
from pack_v2.integrations.avito.access import AvitoAccessChecker
from pack_v2.integrations.avito.documents import AvitoLabelAdapter
from pack_v2.integrations.avito.instances import AvitoInstanceAdapter
from pack_v2.integrations.avito.reader import AvitoReadAdapter
from pack_v2.integrations.avito.shipping import AvitoShippingAdapter
from pack_v2.integrations.ozon.access import OzonAccessChecker
from pack_v2.integrations.ozon.documents import OzonLabelAdapter
from pack_v2.integrations.ozon.instances import OzonInstanceAdapter
from pack_v2.integrations.ozon.reader import OzonReadAdapter
from pack_v2.integrations.ozon.shipping import OzonShippingAdapter
from pack_v2.integrations.public import Connections
from pack_v2.integrations.wildberries.access import WildberriesAccessChecker
from pack_v2.integrations.wildberries.instances import WildberriesInstanceAdapter
from pack_v2.integrations.wildberries.reader import WildberriesReadAdapter
from pack_v2.integrations.yandex.access import YandexAccessChecker
from pack_v2.integrations.yandex.documents import YandexLabelAdapter
from pack_v2.integrations.yandex.instances import YandexInstanceAdapter
from pack_v2.integrations.yandex.reader import YandexReadAdapter
from pack_v2.integrations.yandex.shipping import YandexShippingAdapter
from pack_v2.modules.assembly.public import Assembly
from pack_v2.modules.assembly.readiness import Readiness
from pack_v2.modules.catalog.public import Catalog
from pack_v2.modules.documents.archive import StickerArchive
from pack_v2.modules.documents.public import Documents
from pack_v2.modules.identity.public import Identity
from pack_v2.modules.instance_data.public import InstanceData
from pack_v2.modules.legacy_import.public import LegacyMigration, Source
from pack_v2.modules.marking.public import Marking
from pack_v2.modules.operations.public import Operations
from pack_v2.modules.orders.public import Orders
from pack_v2.modules.printing.public import Printing
from pack_v2.modules.reconciliation.public import Reconciliation
from pack_v2.modules.reports.public import Reports
from pack_v2.modules.returns.public import Returns
from pack_v2.modules.system_update.protocol import runtime_guard
from pack_v2.modules.system_update.public import Updates
from pack_v2.shared.errors import DomainError


def migration_config(settings: Settings) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parent / "migrations"))
    cfg.attributes["settings"] = settings
    return cfg


def generate_env(path: Path, *, native_postgres: bool = False, database_port: int | None = None) -> None:
    port = database_port if database_port is not None else (5432 if native_postgres else 55432)
    if not 1 <= port <= 65535:
        raise DomainError("Порт PostgreSQL должен быть от 1 до 65535")
    database = "ozon_pack_v2" if native_postgres else "pack_v2"
    password = secrets.token_urlsafe(32)
    contents = (
        "# Только новая панель. Старый .env не используется.\n"
        "PACK_V2_ENVIRONMENT=development\n"
        + ("" if native_postgres else f"PACK_V2_POSTGRES_PASSWORD={password}\n")
        + f"PACK_V2_DATABASE_URL=postgresql+psycopg://{database}:{password}@127.0.0.1:{port}/{database}\n"
        f"PACK_V2_SECRET_KEY={secrets.token_urlsafe(48)}\n"
        f"PACK_V2_ENCRYPTION_KEY={Fernet.generate_key().decode()}\n"
        'PACK_V2_ALLOWED_HOSTS=["localhost","127.0.0.1"]\n'
        "PACK_V2_SECURE_COOKIES=false\n"
        "PACK_V2_CATALOG_SYNC_MINUTES=720\n"
        "PACK_V2_ORDERS_SYNC_MINUTES=2\n"
        "PACK_V2_RETURNS_SYNC_MINUTES=10\n"
        "PACK_V2_RETURNS_PICKUP_SYNC_MINUTES=30\n"
        "PACK_V2_ORDERS_LOOKBACK_DAYS=30\n"
        "PACK_V2_SPLIT_ORDERS_ON_PACK=true\n"
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write(contents)
    print(f"Создан {path}; существующие файлы не перезаписываются")


def worker(
    db: Database,
    identity: Identity,
    once: bool,
    catalog: Catalog | None = None,
    catalog_minutes: int = 720,
    orders: Orders | None = None,
    orders_minutes: int = 2,
    instance_data: InstanceData | None = None,
    readiness: Readiness | None = None,
    documents: Documents | None = None,
    archive: StickerArchive | None = None,
    returns: Returns | None = None,
    returns_minutes: int = 10,
    reports: Reports | None = None,
    operations: Operations | None = None,
    assembly: Assembly | None = None,
    updates_state_dir: Path | None = None,
    reconciliation: Reconciliation | None = None,
    pickup_minutes: int | None = None,
) -> None:
    # Instance writes use durable dispatch intents and reconcile ambiguous outcomes.
    queue, stopped = Queue(db), threading.Event()
    scheduled_date = None
    scheduled_at = {}
    if not once:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stopped.set())
    while not stopped.is_set():
        with runtime_guard(updates_state_dir) as allowed:
            if not allowed:
                if once:
                    return
                stopped.wait(2)
                continue
            today = datetime.now(UTC).date().isoformat()
            if today != scheduled_date:
                with db.transaction() as tx:
                    enqueue(tx, "identity.cleanup", "identity.cleanup:" + today)
                if archive:
                    archive.schedule()
                if reports:
                    reports.schedule()
                scheduled_date = today
            for service, minutes, kind in (
                (orders, orders_minutes, "orders.sync"),
                (returns, returns_minutes, "returns.sync"),
                (catalog, catalog_minutes, "catalog.sync"),
                (getattr(catalog, "suppliers", None), 1, "supplier.sync"),
                (orders.warehouses if orders and not once else None, 720, "warehouses.sync"),
            ):
                if service and (kind not in scheduled_at or time.monotonic() - scheduled_at[kind] >= 60):
                    try:
                        if service is returns and pickup_minutes is not None:
                            service.schedule(minutes, pickup_minutes=pickup_minutes)
                        else:
                            service.schedule(minutes)
                    except SQLAlchemyError:
                        logging.warning("%s scheduler delayed", kind)
                    else:
                        scheduled_at[kind] = time.monotonic()
            job = queue.claim(lease_seconds=120)
            if job:
                service = {
                    "returns.sync": returns,
                    "returns.sync_day": returns,
                    "returns.release": returns,
                    "reports.backfill": reports,
                    "catalog.sync": catalog,
                    "supplier.sync": getattr(catalog, "suppliers", None),
                    "orders.sync": orders,
                    "warehouses.sync": orders.warehouses if orders else None,
                    "reconciliation.sync": reconciliation,
                    "orders.operation": operations,
                    "instances.discover": instance_data,
                    "instances.submit": instance_data,
                    "assembly.ready": readiness,
                    "documents.label": documents,
                    "documents.archive": documents,
                    "documents.cleanup": archive,
                }.get(job.kind)
                if service:
                    try:
                        with queue.keep_alive(job):
                            result = service.perform(job)
                        if assembly and job.kind == "orders.sync":
                            assembly.continue_opening(result)
                    except Exception as error:
                        record_error(
                            db,
                            "worker_error",
                            {
                                "kind": job.kind,
                                "type": type(error).__name__,
                                "db_error": database_fields(error),
                            },
                            subject_id=job.id,
                        )
                        raise
                elif job.kind != "identity.cleanup":
                    queue.finish(job, failed=True)
                else:
                    try:
                        identity.cleanup()
                        Printing.cleanup_documents(db)
                    except SQLAlchemyError:
                        logging.warning("identity.cleanup delayed; job=%s", job.id)
                        queue.finish(job, retry=True)
                    else:
                        queue.finish(job)
            if once:
                return
        if not job:
            stopped.wait(2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Управление отдельной панелью v2")
    parser.add_argument("--env-file", type=Path, help="Явный путь к .env.v2; старый .env не читается")
    commands = parser.add_subparsers(dest="command", required=True)
    env = commands.add_parser("generate-env")
    env.add_argument("--output", type=Path, default=Path(".env.v2"))
    env.add_argument("--native-postgres", action="store_true", help="Отдельная база в системной PostgreSQL")
    env.add_argument("--database-port", type=int, help="Порт PostgreSQL")
    commands.add_parser("backup")
    commands.add_parser("migrate").add_argument("--verified-copy", type=UUID, help=argparse.SUPPRESS)
    commands.add_parser("check")
    commands.add_parser("update-preflight", help="Проверка активных сборок для отдельной службы обновления")
    owner = commands.add_parser("create-owner")
    owner.add_argument("--login", required=True)
    work = commands.add_parser("worker")
    work.add_argument("--once", action="store_true")
    legacy = commands.add_parser("legacy-import", help="Проверка/перенос SQLite в отдельную базу v2")
    legacy.add_argument("--source", type=Path, required=True)
    legacy.add_argument("--secret-file", type=Path)
    legacy.add_argument("--owner", required=True)
    legacy.add_argument("--source-name", default="main-panel")
    legacy.add_argument(
        "--apply",
        action="store_true",
        help="Сохранить проверенный перенос; без флага транзакция откатывается",
    )
    diagnostic = commands.add_parser(
        "diagnose", help="Прочитать требования и статусы API без вывода ключей и Честного знака"
    )
    diagnostic.add_argument("--owner", required=True)
    diagnostic.add_argument("--market", choices=("ozon", "yandex", "avito"), required=True)
    diagnostic.add_argument("--order", required=True)
    diagnostic.add_argument("--account", type=UUID)
    args = parser.parse_args(argv)
    try:
        if args.command == "generate-env":
            generate_env(args.output, native_postgres=args.native_postgres, database_port=args.database_port)
            return 0
        settings = load_settings(args.env_file)
        load_models()
        if args.command in ("backup", "migrate"):
            from sqlalchemy import create_engine
            from sqlalchemy.engine import make_url

            from pack_v2.infrastructure.recovery import (
                NATIVE,
                consume_receipt,
                migration_settings,
                verified_backup,
            )

            settings = migration_settings(settings)
            if args.command == "backup":
                print(verified_backup(settings).stem)
                return 0
            url = make_url(settings.database_url.get_secret_value())
            if url.database == NATIVE:
                with create_engine(url, hide_parameters=True).connect() as connection:
                    if connection.scalar(text("SELECT to_regnamespace('pack_v2') IS NOT NULL")):
                        previous = connection.scalar(text("SELECT version_num FROM pack_v2.alembic_version"))
                        if previous != SCHEMA_REVISION:
                            if args.verified_copy:
                                consume_receipt(args.verified_copy, previous)
                            else:
                                print(verified_backup(settings))
            command.upgrade(migration_config(settings), "head")
            print("Миграции новой панели применены")
            return 0
        db = Database(settings)
        try:
            if args.command == "update-preflight":
                with db.engine.connect() as conn:
                    revision = conn.scalar(text("SELECT version_num FROM pack_v2.alembic_version"))
                print(
                    json.dumps(
                        {"active_assemblies": Updates(db, settings).active_assemblies(), "schema": revision}
                    )
                )
            elif args.command == "check":
                with db.engine.connect() as conn:
                    revision = conn.scalar(text("SELECT version_num FROM pack_v2.alembic_version"))
                if revision != SCHEMA_REVISION:
                    raise DomainError("Примените миграции новой панели")
                print("PostgreSQL и версия схемы готовы")
            elif args.command == "create-owner":
                password = getpass.getpass("Пароль владельца (12–128 символов): ")
                if password != getpass.getpass("Повторите пароль: "):
                    raise DomainError("Пароли не совпадают")
                result = Identity(db, settings).bootstrap_owner(args.login, password)
                print(f"Владелец {result.login} создан")
            elif args.command == "legacy-import":
                identity = Identity(db, settings)
                actor = identity.import_owner(args.owner)
                connections = Connections(
                    db,
                    SecretBox.for_purpose(settings, "credentials"),
                    None,
                    order_box=SecretBox.for_purpose(settings, "orders"),
                )
                catalog = Catalog(db, connections)
                orders = Orders(db, connections, catalog)
                marks = Marking(
                    SecretBox.for_purpose(settings, "marking"), settings.secret_key.get_secret_value()
                )
                documents = Documents(db, connections, orders, SecretBox.for_purpose(settings, "documents"))
                source = Source(
                    args.source, args.secret_file.read_text().strip() if args.secret_file else None
                )
                result = LegacyMigration(
                    db,
                    identity,
                    connections,
                    catalog,
                    orders,
                    marks,
                    documents,
                    SecretBox.for_purpose(settings, "legacy"),
                ).run(actor, source, source_name=args.source_name, apply=args.apply)
                print(json.dumps(result, ensure_ascii=False, indent=2))
            elif args.command in ("worker", "diagnose"):
                connections = Connections(
                    db,
                    SecretBox.for_purpose(settings, "credentials"),
                    OzonAccessChecker(),
                    OzonReadAdapter,
                    OzonInstanceAdapter,
                    OzonShippingAdapter,
                    OzonLabelAdapter,
                    yandex_checker=YandexAccessChecker(),
                    yandex_reader_factory=YandexReadAdapter,
                    yandex_instance_factory=YandexInstanceAdapter,
                    yandex_shipping_factory=YandexShippingAdapter,
                    yandex_label_factory=YandexLabelAdapter,
                    avito_checker=AvitoAccessChecker(),
                    avito_reader_factory=AvitoReadAdapter,
                    avito_instance_factory=AvitoInstanceAdapter,
                    avito_shipping_factory=AvitoShippingAdapter,
                    avito_label_factory=AvitoLabelAdapter,
                    order_box=SecretBox.for_purpose(settings, "orders"),
                    wildberries_checker=WildberriesAccessChecker(),
                    wildberries_reader_factory=WildberriesReadAdapter,
                    wildberries_instance_factory=WildberriesInstanceAdapter,
                )
                catalog = Catalog(db, connections)
                orders = Orders(db, connections, catalog, lookback_days=settings.orders_lookback_days)
                instance_data = InstanceData(
                    db,
                    connections,
                    orders,
                    Marking(
                        SecretBox.for_purpose(settings, "marking"), settings.secret_key.get_secret_value()
                    ),
                    SecretBox.for_purpose(settings, "instances"),
                )
                documents = Documents(
                    db,
                    connections,
                    orders,
                    SecretBox.for_purpose(settings, "documents"),
                    label_size=settings.ozon_label_size,
                )
                instance_data.documents = documents
                documents.instances = instance_data
                readiness = Readiness(
                    db,
                    connections,
                    orders,
                    instance_data,
                    auto_split=settings.split_orders_on_pack,
                    documents=documents,
                )
                archive = StickerArchive(
                    db,
                    connections,
                    orders,
                    documents,
                    instance_data.marking,
                    instance_data,
                    readiness,
                    settings.secret_key.get_secret_value(),
                )
                identity = Identity(db, settings)
                assembly = Assembly(
                    db,
                    connections,
                    orders,
                    SecretBox.for_purpose(settings, "assembly"),
                    settings.secret_key.get_secret_value(),
                    instance_data=instance_data,
                    readiness=readiness,
                    documents=documents,
                )
                reports = Reports(db, connections, assembly, orders, identity)
                instance_data.on_data_ready = assembly.instance_data_ready
                readiness.on_complete = reports.capture
                assembly.on_complete = reports.capture
                returns = Returns(
                    db,
                    connections,
                    orders,
                    catalog,
                    instance_data.marking,
                    instance_data,
                    readiness,
                    assembly,
                )
                operations = Operations(db, connections, orders, instance_data, assembly, documents)
                if args.command == "diagnose":
                    actor = identity.import_owner(args.owner)
                    print(
                        json.dumps(
                            operations.diagnose(actor, args.market, args.order, args.account),
                            ensure_ascii=False,
                            indent=2,
                        )
                    )
                    return 0
                worker(
                    db,
                    Identity(db, settings),
                    args.once,
                    catalog,
                    settings.catalog_sync_minutes,
                    orders,
                    settings.orders_sync_minutes,
                    instance_data,
                    readiness,
                    documents,
                    archive,
                    returns=returns,
                    returns_minutes=settings.returns_sync_minutes,
                    pickup_minutes=settings.returns_pickup_sync_minutes,
                    reports=reports,
                    reconciliation=Reconciliation(db, connections, catalog),
                    operations=operations,
                    assembly=assembly,
                    updates_state_dir=settings.updates_state_dir if settings.updates_enabled else None,
                )
        finally:
            db.close()
    except (DomainError, ValidationError) as exc:
        print(str(exc))
        return 2
    except FileExistsError:
        print("Файл уже существует; перезапись запрещена")
        return 2
    except SQLAlchemyError:
        print("Не удалось обратиться к PostgreSQL. Проверьте отдельную базу v2 и миграции")
        return 2
    return 0
