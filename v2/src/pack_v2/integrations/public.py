import hashlib
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from uuid import UUID

from cryptography.fernet import InvalidToken
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pack_v2.infrastructure.crypto import SecretBox
from pack_v2.infrastructure.database import Database
from pack_v2.modules.identity.public import Principal
from pack_v2.shared.errors import Conflict, DomainError, Forbidden

from . import repository as store
from .contracts import (
    MARKET_TITLES,
    AccessChecker,
    AccountLabel,
    AccountView,
    AvitoCredentials,
    OzonCredentials,
    SyncView,
    WildberriesCredentials,
    YandexCredentials,
)
from .documents import LabelFactory
from .instances import InstanceFactory, InstanceSnapshot, OutcomeUnknown
from .models import AccountCheck, MarketplaceAccount
from .reading import (
    AccountSource,
    ExternalReference,
    LineSnapshot,
    MarketplaceReader,
    OfferSnapshot,
    ReaderFactory,
    ReadError,
    ReadPage,
    ShipmentSnapshot,
    SourceChanged,
)
from .shipping import ShippingFactory
from .synchronization import AccountSync
from .wildberries.access import seller_id


def _manager(actor: Principal) -> None:
    actor.require("settings")
    if actor.role not in {"owner", "admin"}:
        raise Forbidden("Управление кабинетами доступно администратору и владельцу")


def _title(value: str) -> str:
    value = value.strip()
    if not 1 <= len(value) <= 200 or any(ord(c) < 32 for c in value):
        raise DomainError("Укажите название кабинета длиной до 200 символов")
    return value


def _client_id(value: str, marketplace="ozon") -> str:
    value = value.strip()
    if marketplace == "avito":
        if (
            not 1 <= len(value) <= 128
            or not value.isascii()
            or any(not (c.isalnum() or c in "-_") for c in value)
        ):
            raise DomainError("Укажите Client ID Авито из кабинета разработчика")
        return value
    if (
        not value.isascii()
        or not value.isdigit()
        or len(value) > 32
        or not value.strip("0")
        or marketplace == "yandex"
        and int(value) >= 2**63
    ):
        raise DomainError(
            "Business ID должен содержать положительный числовой идентификатор Яндекс Маркета"
            if marketplace == "yandex"
            else "Client-Id должен содержать положительный числовой идентификатор Ozon"
        )
    return value


def _key(value: SecretStr, marketplace="ozon") -> bytes:
    raw = value.get_secret_value().strip()
    if (
        not raw
        or len(raw) > (4096 if marketplace == "wildberries" else 512)
        or not raw.isascii()
        or any(c.isspace() or ord(c) < 33 or ord(c) == 127 for c in raw)
    ):
        raise DomainError("Укажите Api-Key без пробелов и управляющих символов")
    return raw.encode("ascii")


class Connections:
    def __init__(
        self,
        db: Database,
        box: SecretBox,
        checker: AccessChecker,
        reader_factory: ReaderFactory | None = None,
        instance_factory: InstanceFactory | None = None,
        shipping_factory: ShippingFactory | None = None,
        label_factory: LabelFactory | None = None,
        *,
        yandex_checker=None,
        yandex_reader_factory=None,
        yandex_instance_factory=None,
        yandex_shipping_factory=None,
        yandex_label_factory=None,
        avito_checker=None,
        avito_reader_factory=None,
        avito_instance_factory=None,
        avito_shipping_factory=None,
        avito_label_factory=None,
        order_box=None,
        wildberries_checker=None,
        wildberries_reader_factory=None,
        wildberries_instance_factory=None,
    ):
        self.db, self.box, self.checker = db, box, checker
        self.order_box = order_box or box
        self.reader_factory = reader_factory
        self.instance_factory = instance_factory
        self.shipping_factory = shipping_factory
        self.label_factory = label_factory
        self.yandex_checker = yandex_checker
        self.yandex_reader_factory = yandex_reader_factory
        self.yandex_instance_factory = yandex_instance_factory
        self.yandex_shipping_factory = yandex_shipping_factory
        self.yandex_label_factory = yandex_label_factory
        self.avito_checker = avito_checker
        self.avito_reader_factory = avito_reader_factory
        self.avito_instance_factory = avito_instance_factory
        self.avito_shipping_factory = avito_shipping_factory
        self.avito_label_factory = avito_label_factory
        self.avito_resolver = None
        self.wildberries_checker = wildberries_checker
        self.wildberries_reader_factory = wildberries_reader_factory
        self.wildberries_instance_factory = wildberries_instance_factory
        self.wildberries_resolver = None

    def _factory(self, kind, source):
        prefix = source.marketplace + "_" if source.marketplace != "ozon" else ""
        return getattr(self, prefix + kind + "_factory", None)

    def _client(self, factory, source, credentials):
        if source.marketplace == "avito":
            return factory(source, credentials, resolver=self.avito_resolver)
        if source.marketplace == "wildberries":
            return factory(source, credentials, resolver=self.wildberries_resolver)
        return factory(source, credentials)

    def account_labels(self, actor: Principal, section: str = "products") -> list[AccountLabel]:
        if not actor.can(section):
            actor.require("settings")
        with self.db.transaction(actor) as tx:
            return [
                AccountLabel(a.id, a.title, a.marketplace, a.active, a.credential_revision)
                for a in tx.scalars(
                    select(MarketplaceAccount).order_by(MarketplaceAccount.title, MarketplaceAccount.id)
                )
            ]

    @staticmethod
    def account_label(tx, account_id):
        """Backend read port. Callers authorize their own section; no secrets are returned."""
        saved = store.account(tx, account_id)
        return AccountLabel(saved.id, saved.title, saved.marketplace, saved.active, saved.credential_revision)

    def sync_accounts(self) -> list[AccountSource]:
        """Backend scheduler only; no credentials or user-facing endpoint."""
        with self.db.transaction() as tx:
            return [
                AccountSource(a.id, a.marketplace, a.credential_revision)
                for a in tx.scalars(
                    select(MarketplaceAccount).where(
                        MarketplaceAccount.active.is_(True),
                        MarketplaceAccount.marketplace.in_(tuple(MARKET_TITLES)),
                    )
                )
            ]

    @staticmethod
    def archive_account_lock(tx, account_id):
        saved = store.account(tx, account_id, lock=True)
        return AccountLabel(saved.id, saved.title, saved.marketplace, saved.active, saved.credential_revision)

    def source_for_sync(self, tx: Session, account_id: UUID) -> AccountSource:
        """Backend UoW boundary; callers authorize the command before entering here."""
        saved = store.account(tx, account_id, lock=True)
        if not saved.active:
            raise SourceChanged("Кабинет отключён")
        if saved.marketplace not in MARKET_TITLES:
            raise DomainError("Адаптер этой площадки ещё не подключён")
        return AccountSource(saved.id, saved.marketplace, saved.credential_revision)

    def source_at_revision(self, tx, account_id, revision):
        current = self.source_for_sync(tx, account_id)
        if current.credential_revision != revision:
            raise SourceChanged("Ключи кабинета изменились. Повторите загрузку")
        return current

    def lock_source(self, tx: Session, source: AccountSource) -> None:
        current = self.source_for_sync(tx, source.account_id)
        if current != source:
            raise SourceChanged("Ключи кабинета изменились. Повторите загрузку")

    @contextmanager
    def reader_for_sync(self, source: AccountSource):
        """Trusted backend entry point: source comes from a persisted, authorized job."""
        factory = self._factory("reader", source)
        if factory is None:
            raise DomainError("Адаптер чтения не настроен")
        with self.db.transaction() as tx:
            self.lock_source(tx, source)
            credentials = self._credentials(tx, source.account_id)
        with self._client(factory, source, credentials) as reader:
            yield reader
        with self.db.transaction() as tx:
            self.lock_source(tx, source)

    @contextmanager
    def instance_client(self, source: AccountSource):
        factory = self._factory("instance", source)
        if factory is None:
            raise DomainError("Адаптер данных экземпляров не настроен")
        with self.db.transaction() as tx:
            self.lock_source(tx, source)
            credentials = self._credentials(tx, source.account_id)
        with self._client(factory, source, credentials) as client:
            yield client
        with self.db.transaction() as tx:
            self.lock_source(tx, source)

    @contextmanager
    def shipping_client(self, source: AccountSource):
        factory = self._factory("shipping", source)
        if factory is None:
            raise DomainError("Адаптер сборки не настроен")
        with self.db.transaction() as tx:
            self.lock_source(tx, source)
            credentials = self._credentials(tx, source.account_id)
        with self._client(factory, source, credentials) as client:
            yield client
        with self.db.transaction() as tx:
            self.lock_source(tx, source)

    @contextmanager
    def label_client(self, source: AccountSource):
        factory = self._factory("label", source)
        if factory is None:
            raise DomainError("Адаптер стикеров не настроен")
        with self.db.transaction() as tx:
            self.lock_source(tx, source)
            credentials = self._credentials(tx, source.account_id)
        with self._client(factory, source, credentials) as client:
            yield client
        with self.db.transaction() as tx:
            self.lock_source(tx, source)

    @contextmanager
    def reader(self, actor: Principal, account_id: UUID):
        _manager(actor)
        with self.db.transaction() as tx:
            source = self.source_for_sync(tx, account_id)
        with self.reader_for_sync(source) as reader:
            yield reader

    def assert_source_current(self, actor: Principal, source: AccountSource) -> None:
        """Freshness check only. Writes must use lock_source in the same UoW."""
        _manager(actor)
        with self.db.transaction() as tx:
            self.lock_source(tx, source)

    def _credentials(
        self, tx, account_id: UUID
    ) -> OzonCredentials | YandexCredentials | AvitoCredentials | WildberriesCredentials:
        values = store.secrets_for(tx, account_id)
        market = store.account(tx, account_id).marketplace
        yandex = market == "yandex"
        try:
            if market == "wildberries":
                return WildberriesCredentials(SecretStr(self.box.open(values["api_key"]).decode("ascii")))
            return (
                YandexCredentials if yandex else AvitoCredentials if market == "avito" else OzonCredentials
            )(
                self.box.open(values["business_id" if yandex else "client_id"]).decode("ascii"),
                SecretStr(self.box.open(values["api_key"]).decode("ascii")),
            )
        except (KeyError, InvalidToken, UnicodeError):
            raise DomainError(
                "Не удалось прочитать ключи кабинета. Проверьте ключ шифрования панели"
            ) from None

    def create(
        self, actor: Principal, title: str, client_id: str, api_key: SecretStr, *, marketplace="ozon"
    ) -> UUID:
        actor.require("integrations")
        if marketplace not in MARKET_TITLES:
            raise DomainError("Площадка не поддерживается")
        title, api_key_bytes = _title(title), _key(api_key, marketplace)
        client_id = (
            seller_id(api_key_bytes) if marketplace == "wildberries" else _client_id(client_id, marketplace)
        )
        fingerprint = hashlib.sha256(
            (marketplace + "\0" + (client_id if marketplace == "avito" else client_id.lstrip("0"))).encode(
                "ascii"
            )
        ).hexdigest()
        try:
            with self.db.transaction() as tx:
                saved = MarketplaceAccount(
                    marketplace=marketplace,
                    title=title,
                    active=True,
                    identity_fingerprint=fingerprint,
                    credential_revision=1,
                )
                tx.add(saved)
                tx.flush()
                store.save_secret(
                    tx,
                    saved.id,
                    "business_id" if marketplace == "yandex" else "client_id",
                    self.box.seal(client_id.encode("ascii")),
                )
                store.save_secret(tx, saved.id, "api_key", self.box.seal(api_key_bytes))
                store.audit(tx, actor.id, saved.id, "account_created")
                return saved.id
        except IntegrityError as exc:
            name = {"yandex": "Business ID", "wildberries": "ID продавца Wildberries"}.get(
                marketplace, "Client-Id"
            )
            raise Conflict(f"Кабинет с этим {name} уже добавлен. Найдите его в списке кабинетов") from exc

    def import_legacy_account(self, tx, actor, row):
        actor.require("integrations")
        market = row["marketplace"]
        if market not in ("ozon", "yandex", "avito"):
            raise DomainError("Не поддерживается площадка старого кабинета")
        client_id = _client_id(row["client_id"], market)
        key = _key(SecretStr(row["api_key"]))
        fingerprint = hashlib.sha256(
            (market + "\0" + (client_id if market == "avito" else client_id.lstrip("0"))).encode("ascii")
        ).hexdigest()
        if tx.scalar(
            select(MarketplaceAccount.id).where(
                MarketplaceAccount.marketplace == market,
                MarketplaceAccount.identity_fingerprint == fingerprint,
            )
        ):
            raise Conflict("Кабинет старой панели уже существует в v2. Используйте чистую базу для переноса")
        saved = MarketplaceAccount(
            marketplace=market,
            title=_title(row["title"]),
            active=bool(row["active"]),
            identity_fingerprint=fingerprint,
            credential_revision=1,
        )
        tx.add(saved)
        tx.flush()
        store.save_secret(
            tx,
            saved.id,
            "business_id" if market == "yandex" else "client_id",
            self.box.seal(client_id.encode("ascii")),
        )
        store.save_secret(tx, saved.id, "api_key", self.box.seal(key))
        return saved.id

    def update(
        self,
        actor: Principal,
        account_id: UUID,
        revision: int,
        title: str,
        api_key: SecretStr | None = None,
        *,
        client_secret: SecretStr | None = None,
    ) -> None:
        actor.require("integrations")
        title = _title(title)
        if api_key is not None and client_secret is not None:
            raise DomainError("Укажите один ключ выбранной площадки")
        key = client_secret if client_secret is not None else api_key
        with self.db.transaction() as tx:
            saved = store.account(tx, account_id, lock=True)
            raw = _key(key, saved.marketplace) if key and key.get_secret_value().strip() else None
            self._revision(saved, revision)
            if client_secret is not None and saved.marketplace != "avito":
                raise DomainError("Client secret используется только для Авито")
            saved.title, saved.revision = title, saved.revision + 1
            if raw is not None:
                try:
                    # Do not mix keys from different encryption configurations.
                    old_id = self.box.open(
                        store.secrets_for(tx, account_id)[
                            "business_id" if saved.marketplace == "yandex" else "client_id"
                        ]
                    )
                except (KeyError, InvalidToken) as exc:
                    raise DomainError(
                        "Не удалось прочитать идентификатор кабинета. Проверьте ключ шифрования панели"
                    ) from exc
                if saved.marketplace == "wildberries" and seller_id(raw) != old_id.decode("ascii"):
                    raise DomainError("Новый токен принадлежит другому продавцу Wildberries")
                store.save_secret(tx, saved.id, "api_key", self.box.seal(raw))
                saved.credential_revision += 1
                store.invalidate_running(tx, account_id)
            store.audit(tx, actor.id, saved.id, "account_credentials_updated" if raw else "account_updated")

    def set_active(self, actor: Principal, account_id: UUID, revision: int, active: bool) -> None:
        actor.require("integrations")
        with self.db.transaction() as tx:
            saved = store.account(tx, account_id, lock=True)
            self._revision(saved, revision)
            saved.active, saved.revision = active, saved.revision + 1
            store.audit(tx, actor.id, saved.id, "account_enabled" if active else "account_disabled")

    def list_accounts(self, actor: Principal) -> list[AccountView]:
        actor.require("integrations")
        now, result = datetime.now(UTC), []
        with self.db.transaction() as tx:
            accounts, secrets, checks = store.listing(tx)
            for saved in accounts:
                values, checked = secrets.get(saved.id, {}), checks.get(saved.id)
                client_id, business_id, error = None, None, None
                try:
                    if "client_id" in values:
                        client_id = self.box.open(values["client_id"]).decode("ascii")
                    if "business_id" in values:
                        business_id = self.box.open(values["business_id"]).decode("ascii")
                except (InvalidToken, UnicodeError):
                    error = "Не удалось прочитать идентификатор кабинета. Проверьте ключ шифрования панели"
                status, checked_at, details = "unverified", None, []
                if (
                    checked
                    and checked.credential_revision == saved.credential_revision
                    and checked.status != "stale"
                ):
                    status = checked.status
                    if status == "checking" and checked.lease_until <= now:
                        status = "unavailable"
                    checked_at, details = checked.finished_at, checked.results
                if (
                    error
                    or not (business_id if saved.marketplace == "yandex" else client_id)
                    or "api_key" not in values
                ):
                    status, checked_at, details = "unverified", None, []
                result.append(
                    AccountView(
                        saved.id,
                        saved.marketplace,
                        saved.title,
                        saved.active,
                        saved.revision,
                        client_id,
                        "api_key" in values,
                        status,
                        checked_at,
                        details,
                        error,
                        business_id,
                    )
                )
        return result

    def verify(self, actor: Principal, account_id: UUID, revision: int) -> list[dict]:
        actor.require("integrations")
        now = datetime.now(UTC)
        with self.db.transaction() as tx:
            saved = store.account(tx, account_id, lock=True)
            self._revision(saved, revision)
            checker = (
                getattr(self, saved.marketplace + "_checker", None)
                if saved.marketplace != "ozon"
                else self.checker
            )
            if saved.marketplace not in MARKET_TITLES or checker is None:
                raise DomainError("Проверка этой площадки ещё не подключена")
            pending = store.running(tx, account_id)
            if pending and pending.lease_until > now:
                raise Conflict("Проверка этого кабинета уже выполняется")
            store.invalidate_running(tx, account_id)
            credentials = self._credentials(tx, account_id)
            check = AccountCheck(
                account_id=account_id,
                credential_revision=saved.credential_revision,
                lease_until=now + timedelta(seconds=120),
            )
            tx.add(check)
            tx.flush()
            check_id, credential_revision = check.id, saved.credential_revision
            # All network work is outside the database transaction and account lock.
            market = saved.marketplace
        results = [asdict(item) for item in checker.check(credentials)]
        if market == "wildberries":
            expected = (
                ("orders", "Заказы eDBS"),
                ("products", "Каталог товаров"),
                ("returns", "Возвраты продавцу"),
            )
        else:
            expected = (
                ("orders", "Заказы FBS"),
                ("products", "Товары"),
                ("campaigns", "Магазины") if market == "yandex" else ("returns", "Возвраты"),
            )
        if len(results) != len(expected) or {r["code"] for r in results} != {c for c, _ in expected}:
            results = [
                {
                    "code": code,
                    "title": title,
                    "status": "invalid_response",
                    "message": "Проверка вернула неполный результат. Повторите позже",
                }
                for code, title in expected
            ]
        now = datetime.now(UTC)
        with self.db.transaction() as tx:
            saved = store.account(tx, account_id, lock=True)
            check = tx.get(AccountCheck, check_id)
            if (
                saved.credential_revision != credential_revision
                or check.status != "checking"
                or check.lease_until <= now
            ):
                raise Conflict("Ключи изменились или проверка устарела. Повторите проверку кабинета")
            statuses = {r["status"] for r in results}
            if statuses == {"passed"}:
                status = "passed"
            elif "passed" in statuses:
                status = "partial"
            elif statuses & {"denied", "unauthorized"}:
                status = "failed"
            else:
                status = "unavailable"
            check.status, check.finished_at, check.results = status, now, results
            store.audit(
                tx,
                actor.id,
                account_id,
                "account_access_checked",
                details={
                    "ok": status == "passed",
                    "message": {
                        "passed": "Доступ к кабинету подтверждён",
                        "partial": "Подтверждена только часть прав доступа к кабинету",
                        "failed": "Площадка отклонила проверку доступа к кабинету",
                        "unavailable": "Проверка доступа к кабинету недоступна",
                    }[status],
                },
            )
        return results

    @staticmethod
    def _revision(saved, expected: int) -> None:
        if expected != saved.revision:
            raise Conflict("Настройки кабинета изменились. Обновите страницу и повторите действие")


__all__ = [
    "Connections",
    "AccountView",
    "AccountLabel",
    "AccountSource",
    "SyncView",
    "ExternalReference",
    "LineSnapshot",
    "AccountSync",
    "SourceChanged",
    "MarketplaceReader",
    "OfferSnapshot",
    "ShipmentSnapshot",
    "ReadPage",
    "ReadError",
    "InstanceFactory",
    "InstanceSnapshot",
    "OutcomeUnknown",
]
