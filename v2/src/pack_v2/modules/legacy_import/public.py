"""Import is atomic and repeatable; dry-run executes the same writes and rolls them back."""

import base64
import hashlib
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError

from pack_v2.infrastructure.models import AuditEvent, Job
from pack_v2.integrations.avito.reader import AvitoReadAdapter
from pack_v2.integrations.ozon.normalize import shipment as ozon_shipment
from pack_v2.integrations.reading import AccountSource
from pack_v2.integrations.yandex.reader import YandexReadAdapter
from pack_v2.modules.documents.public import validate_pdf
from pack_v2.modules.marking.public import UnitBinding
from pack_v2.modules.printing.public import Printing
from pack_v2.modules.reports.public import Reports
from pack_v2.modules.returns.public import Returns
from pack_v2.shared.errors import Conflict, DomainError, Forbidden, NotFound

from .models import LegacyArchive, LegacyImport
from .source import Source


def moment(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    except (ValueError, AttributeError, TypeError):
        return datetime.now(UTC)


def json_value(value, default):
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        raise DomainError("Старая панель содержит повреждённые JSON-данные") from None


class LegacyMigration:
    def __init__(self, db, identity, connections, catalog, orders, marking, documents, box):
        self.db, self.identity, self.connections, self.catalog = db, identity, connections, catalog
        self.orders, self.marking, self.documents, self.box = orders, marking, documents, box

    def run(self, actor, source, *, source_name="main-panel", apply=False):
        try:
            return self._run(actor, source, source_name=source_name, apply=apply)
        except IntegrityError:
            raise Conflict(
                "Перенос остановлен из-за конфликта идентификаторов или данных. Все изменения v2 отменены"
            ) from None
        except (ValueError, TypeError, KeyError):
            raise DomainError(
                "Структура данных старой панели не распознана. Перенос полностью отменён"
            ) from None

    def _run(self, actor, source, *, source_name, apply):
        if actor.role != "owner":
            raise Forbidden("Перенос доступен только владельцу")
        if not source_name or len(source_name) > 128 or not source_name.isprintable():
            raise DomainError("Укажите имя источника до 128 символов")
        if not isinstance(source, Source):
            raise DomainError("Нужен проверенный снимок базы SQLite")
        with self.db.transaction() as tx:
            tx.execute(text("SELECT pg_advisory_xact_lock(721047230)"))
            old = tx.scalar(select(LegacyImport).where(LegacyImport.source_name == source_name))
            if old:
                if old.fingerprint != source.fingerprint:
                    raise Conflict(
                        "Этот источник уже перенесён, но SQLite изменилась. Повторный импорт поверх данных запрещён"
                    )
                return dict(old.report, already_imported=True)
            if tx.scalar(
                select(Job.id)
                .where(
                    or_(
                        Job.status == "running",
                        (Job.status == "pending")
                        & Job.kind.not_in(
                            ("identity.cleanup", "documents.cleanup", "documents.archive", "reports.backfill")
                        ),
                    )
                )
                .limit(1)
            ):
                raise Conflict("Остановите worker v2 и дождитесь завершения заданий перед переносом")
            self.orders.import_guard(tx)
            self.catalog.import_guard(tx)
            imported = LegacyImport(
                id=uuid4(),
                source_name=source_name,
                fingerprint=source.fingerprint,
                actor_id=actor.id,
                report={},
            )
            tx.add(imported)
            tx.flush()
            report = {
                "source": source_name,
                "fingerprint": source.fingerprint,
                "applied": apply,
                "users": 0,
                "accounts": 0,
                "products": 0,
                "shipments": 0,
                "marking_bound": 0,
                "marking_released": 0,
                "stickers": 0,
                "history": 0,
                "warnings": [],
            }
            users = [dict(r, sections=json_value(r.get("sections"), None)) for r in source.rows("users")]
            self.identity.import_legacy(tx, actor, users)
            report["users"] = len(users)
            accounts = {}
            for row in source.rows("accounts"):
                value = dict(row, api_key=source.decrypt(row.get("api_key")))
                aid = self.connections.import_legacy_account(tx, actor, value)
                accounts[row["id"]] = aid, row["marketplace"]
            report["accounts"] = len(accounts)
            products = [dict(r, barcodes=json_value(r.get("barcodes"), [])) for r in source.rows("products")]
            self.catalog.import_legacy(
                tx,
                actor,
                accounts,
                products,
                source.rows("product_links"),
                source.rows("product_sets"),
                source.rows("product_set_items"),
                source.rows("product_link_skips"),
            )
            report["products"] = len(products)
            values = {r["key"]: r["value"] for r in source.rows("kv")}
            Printing.import_settings(tx, values)
            Reports.import_settings(tx, values)
            Returns.import_settings(tx, values)
            formats = json_value(values.get("label_formats"), {})
            self.documents.configure(
                tx, ozon_size=formats.get("ozon:label"), yandex_format=formats.get("yandex:label")
            )
            shipments = self._orders(tx, source, accounts, imported.id, report)
            self._marks(tx, source, accounts, shipments, report)
            self._stickers(tx, source, accounts, shipments, imported.id, report)
            for category in ("shipped_items", "return_acts", "returns", "yandex_returns", "events"):
                for row in source.rows(category):
                    # Raw API responses and secrets are not exposed through the historical report.
                    value = {
                        k: v
                        for k, v in row.items()
                        if k not in ("raw", "payload", "buyer_name", "customer", "code", "barcode")
                    }
                    self._archive(
                        tx,
                        imported.id,
                        category,
                        str(row.get("account_id", "")) + ":" + str(row.get("id", uuid4())),
                        value,
                    )
                    report["history"] += 1
            report["warnings"].append(
                "Старые отчёты, акты и журнал сохранены в разделе «Архив основной панели»; рабочие сессии и задания старой версии не запускаются"
            )
            imported.report = report
            tx.add(
                AuditEvent(
                    kind="legacy_import_completed",
                    actor_id=actor.id,
                    subject_id=imported.id,
                    details={
                        "message": "Перенесены данные основной панели",
                        "shipments": report["shipments"],
                        "marking_bound": report["marking_bound"],
                    },
                )
            )
            tx.flush()
            if not apply:
                tx.rollback()
            return report

    def _orders(self, tx, source, accounts, import_id, report):
        result = {}
        for table, market in (("postings", "ozon"), ("yandex_orders", "yandex"), ("avito_orders", "avito")):
            for row in source.rows(table):
                raw = json_value(row.get("raw"), None)
                if not raw:
                    self._archive(
                        tx,
                        import_id,
                        "orders",
                        table
                        + ":"
                        + str(row["account_id"])
                        + ":"
                        + str(row.get("posting_number") or row.get("id")),
                        {
                            k: v
                            for k, v in row.items()
                            if k
                            in (
                                "id",
                                "account_id",
                                "posting_number",
                                "order_number",
                                "status",
                                "substatus",
                                "updated_at",
                            )
                        },
                    )
                    report["history"] += 1
                    report["warnings"].append(
                        "Заказ без исходных данных оставлен только в истории: "
                        + table
                        + ":"
                        + str(row.get("posting_number") or row.get("id"))
                    )
                    continue
                aid, saved_market = accounts[row["account_id"]]
                if saved_market != market:
                    raise Conflict("Заказ старой панели относится к другой площадке кабинета")
                native = AccountSource(aid, market, 1)
                adapter = SimpleNamespace(source=native)
                try:
                    snapshot = (
                        ozon_shipment(native, raw, moment(row.get("updated_at")))
                        if market == "ozon"
                        else YandexReadAdapter.shipment(adapter, raw)
                        if market == "yandex"
                        else AvitoReadAdapter.shipment(adapter, raw)
                    )
                except DomainError:
                    raise DomainError(
                        "Исходные данные заказа не соответствуют контракту v2: "
                        + table
                        + ":"
                        + str(row.get("posting_number") or row.get("id"))
                    ) from None
                self.orders.packing_observe(tx, native, snapshot)
                ids = self.orders.packing_ids(tx, aid, {snapshot.source_id})
                if len(ids) != 1:
                    raise Conflict("Не удалось сопоставить номер импортированного отправления")
                key = row["account_id"], str(row.get("posting_number") or row["id"])
                result[key] = next(iter(ids))
                if market == "avito":
                    result[row["account_id"], snapshot.source_id] = next(iter(ids))
                report["shipments"] += 1
        return result

    def _marks(self, tx, source, accounts, shipments, report):
        orders = {r["id"]: r for r in source.rows("marking_orders")}
        archive = {r["id"]: r for r in source.rows("sticker_orders")}
        if any(
            r.get("state") == "bound" and r.get("code_id") is None for r in source.rows("marking_registry")
        ):
            raise Conflict(
                "В старой панели есть резерв маркировки без кода. Сначала выполните сверку реестра"
            )
        registry = {
            r.get("code_id"): r for r in source.rows("marking_registry") if r.get("code_id") is not None
        }
        codes = []
        for value in source.rows("marking_codes"):
            order = orders.get(value["marking_order_id"])
            if order is None:
                raise Conflict("Найдена маркировка без заказа в старой панели")
            reg = registry.get(value["id"])
            if reg and reg["state"] == "bound" and not value["active"]:
                raise Conflict(
                    "Найден старый резерв неактивного Честного знака. Сначала выполните сверку в основной панели: запись "
                    + str(value["id"])
                )
            bound = reg["state"] == "bound" if reg else bool(value["active"])
            codes.append((bound, order["account_id"], order["order_id"], value, None))
        for value in source.rows("marking_releases"):
            old = archive.get(value["archive_id"])
            if old is None:
                raise Conflict("Архив отвязанной маркировки не сопоставлен")
            codes.append(
                (False, value["account_id"], old["order_id"], value, moment(value.get("released_at")))
            )
        for bound, account_id, order_id, value, released_at in sorted(codes, key=lambda v: v[0]):
            shipment_id = shipments.get((account_id, str(order_id)))
            if shipment_id is None:
                raise Conflict(
                    "Честный знак относится к заказу без исходных данных. Перенос остановлен: "
                    + str(value["id"])
                )
            manifest = self.orders.packing_manifest(tx, shipment_id)
            key = str(value["item_key"])
            lines = [
                i
                for i in manifest.items
                if i.source_line_id == key
                or any(
                    k in ("sku", "item_id", "product_id", "offer_id") and v == key for k, v in i.references
                )
            ]
            if len(lines) != 1:
                raise Conflict("Не удалось однозначно сопоставить товар Честного знака при переносе")
            units = self.orders.import_units(tx, manifest)
            unit = next(
                (u for u in units if u.item_id == lines[0].item_id and u.ordinal == value["unit_no"]), None
            )
            if unit is None:
                raise Conflict("Не найдена физическая единица импортируемой маркировки")
            binding = UnitBinding(
                manifest.account_id,
                manifest.order_id,
                shipment_id,
                unit.unit_id,
                unit.allocation_id,
                manifest.posting_number,
            )
            code = source.code(value["code"])
            parsed = self.marking.validate(code)
            if value.get("gtin") != parsed.gtin or value.get("serial") != parsed.serial:
                raise Conflict(
                    "GTIN или серия старой маркировки не совпадает с полным кодом. Запись " + str(value["id"])
                )
            self.marking.import_legacy(
                tx,
                binding,
                code,
                accepted=value.get("status") == "accepted",
                released=not bound,
                released_at=released_at,
            )
            tx.flush()
            report["marking_bound" if bound else "marking_released"] += 1

    def _stickers(self, tx, source, accounts, shipments, import_id, report):
        latest = {}
        for version in source.rows("sticker_versions"):
            if version["archive_id"] not in latest or version["id"] > latest[version["archive_id"]]["id"]:
                latest[version["archive_id"]] = version
        for row in source.rows("sticker_orders"):
            version = latest.get(row["id"])
            if not version:
                continue
            if moment(version["saved_at"]) < self.documents.archive_start(datetime.now(UTC)):
                continue
            validate_pdf(version["pdf"])
            if version.get("digest") and hashlib.sha256(version["pdf"]).hexdigest() != version["digest"]:
                raise Conflict(
                    "Контрольная сумма старого стикера не совпадает с файлом. Запись " + str(version["id"])
                )
            shipment_id = shipments.get((row["account_id"], row["order_id"]))
            if shipment_id is None:
                self._archive(
                    tx,
                    import_id,
                    "stickers",
                    str(row["id"]),
                    {
                        "posting_number": row["order_id"],
                        "pdf": base64.b64encode(version["pdf"]).decode(),
                        "saved_at": version["saved_at"],
                    },
                )
                report["warnings"].append(
                    "Стикер без исходного заказа сохранён в архиве основной панели: " + row["order_id"]
                )
                continue
            aid, market = accounts[row["account_id"]]
            aliases = [r["alias"] for r in source.rows("sticker_aliases") if r["archive_id"] == row["id"]]
            self.documents.import_legacy(
                tx,
                shipment_id,
                AccountSource(aid, market, 1),
                version["pdf"],
                moment(version["saved_at"]),
                aliases,
            )
            report["stickers"] += 1

    def _archive(self, tx, import_id, category, external_id, value):
        tx.add(
            LegacyArchive(
                import_id=import_id,
                category=category,
                external_id=external_id,
                encrypted_values=self.box.seal(json.dumps(value, ensure_ascii=True, default=str).encode()),
            )
        )

    def listing(self, actor, category="shipped_items", page=1, *, size=50):
        if actor.account_ids is not None:
            raise Forbidden("У записей старого архива нет проверенной привязки к кабинетам")
        actor.require("logs" if category == "events" else "stickers" if category == "stickers" else "reports")
        if (
            category
            not in (
                "shipped_items",
                "return_acts",
                "returns",
                "yandex_returns",
                "events",
                "stickers",
                "orders",
            )
            or not 1 <= page <= 10000
        ):
            raise DomainError("Проверьте раздел архива и страницу")
        with self.db.transaction() as tx:
            total = tx.scalar(
                select(func.count()).select_from(LegacyArchive).where(LegacyArchive.category == category)
            )
            rows = list(
                tx.scalars(
                    select(LegacyArchive)
                    .where(LegacyArchive.category == category)
                    .order_by(LegacyArchive.created_at.desc(), LegacyArchive.id)
                    .offset((page - 1) * size)
                    .limit(size)
                )
            )
            result = []
            for row in rows:
                value = json.loads(self.box.open(row.encrypted_values))
                value.pop("pdf", None)
                result.append({"id": str(row.id), "data": value})
            return {
                "items": result,
                "more": page * size < total,
                "pages": max(1, (total + size - 1) // size),
                "page": page,
                "category": category,
            }

    def file(self, actor, record_id):
        if actor.account_ids is not None:
            raise Forbidden("У записей старого архива нет проверенной привязки к кабинетам")
        actor.require("stickers")
        with self.db.transaction() as tx:
            row = tx.get(LegacyArchive, record_id)
            if row is None or row.category != "stickers":
                raise NotFound("Исторический стикер не найден")
            value = json.loads(self.box.open(row.encrypted_values))
            return base64.b64decode(value["pdf"], validate=True)


__all__ = ["LegacyMigration", "Source"]
