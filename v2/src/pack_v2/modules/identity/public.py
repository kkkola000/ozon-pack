import hashlib
import hmac
import secrets
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from pydantic import AfterValidator, Field
from sqlalchemy.exc import IntegrityError

from pack_v2.infrastructure.config import Settings
from pack_v2.infrastructure.database import Database
from pack_v2.shared.errors import Conflict, DomainError, Forbidden, RateLimited

from . import legacy
from . import repository as store
from .domain import MARK_RIGHTS, ROLES, SECTION_LABELS, SECTIONS, Authenticated, Principal, normalize_login


def _unique_sections(items: list[str]) -> list[str]:
    if len(set(items)) != len(items):
        raise ValueError("Разделы не должны повторяться")
    return items


SectionList = Annotated[list[str], Field(max_length=len(SECTIONS)), AfterValidator(_unique_sections)]


_hasher = PasswordHasher()
_dummy_hash = _hasher.hash(secrets.token_urlsafe(32))


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def _password(value: str) -> str:
    if not 12 <= len(value) <= 128:
        raise DomainError("Пароль должен содержать от 12 до 128 символов")
    return _hasher.hash(value)


class Identity:
    def import_owner(self, login):
        with self.db.transaction() as tx:
            user = store.find_user(tx, normalize_login(login))
            if not user or not user.active or user.role != "owner":
                raise Forbidden("Для переноса нужен действующий владелец базы v2")
            return store.principal(tx, user)

    @staticmethod
    def import_legacy(tx, actor, rows):
        if actor.role != "owner":
            raise Forbidden("Перенос сотрудников доступен только владельцу")
        result = {}
        for row in rows:
            normalized = normalize_login(row["login"])
            old = store.find_user(tx, normalized)
            if old:
                if old.id != actor.id or row["role"] != "owner":
                    raise Conflict("Логин сотрудника уже существует в v2: " + row["login"])
                result[row["id"]] = old.id
                continue
            if row["role"] not in ROLES or not legacy.valid_hash(row["password_hash"]):
                raise DomainError("Не поддерживается роль или хеш пароля сотрудника старой панели")
            defaults = (
                {"pack", "orders", "returns"}
                if row["role"] == "packer"
                else SECTIONS - {"economics", "economics_edit"} - MARK_RIGHTS
            )
            sections = frozenset(defaults if row.get("sections") is None else row["sections"])
            sections = sections & SECTIONS
            imported = store.add_user(
                tx, row["login"], normalized, row["password_hash"], row["role"], sections
            )
            from .models import User

            tx.get(User, imported.id).active = bool(row["active"])
            result[row["id"]] = imported.id
        return result

    @staticmethod
    def job_actor(tx, user_id, section):
        from .models import User

        user = tx.get(User, user_id)
        if not user or not user.active:
            raise Forbidden("Сотрудник отключён")
        actor = store.principal(tx, user)
        actor.require(section)
        return actor

    @staticmethod
    def require_manager(tx, actor):
        from .models import User

        actor.require("settings")
        user = tx.get(User, actor.id)
        if not user or not user.active or user.role not in ("owner", "admin"):
            raise Forbidden("Изменять данные может владелец или администратор")

    @staticmethod
    def actor_labels(tx, ids):
        from sqlalchemy import select

        from .models import User

        return dict(tx.execute(select(User.id, User.login).where(User.id.in_(ids))).all())

    def warehouse_choices(self, actor):
        actor.require("settings")
        with self.db.transaction(actor) as tx:
            return store.warehouse_choices(tx)

    def list_users(self, actor):
        from .staff import listing

        return listing(self, actor)

    def update_user(self, actor, user_id, revision, **values):
        from .staff import edit

        return edit(self, actor, user_id, revision, **values)

    def __init__(self, db: Database, settings: Settings):
        self.db, self.settings = db, settings

    def bootstrap_owner(self, login: str, password: str) -> Principal:
        normalized, hashed = normalize_login(login), _password(password)
        try:
            with self.db.transaction() as tx:
                # Serialize first-owner creation across CLI processes.
                if store.lock_bootstrap(tx):
                    raise Conflict("Владелец уже создан")
                user = store.add_user(tx, login.strip(), normalized, hashed, "owner", SECTIONS)
                store.audit(tx, "owner_created", subject_id=user.id)
                return user
        except IntegrityError as exc:
            raise Conflict("Этот логин уже занят") from exc

    def create_user(
        self,
        actor: Principal,
        login: str,
        password: str,
        role: str,
        sections: frozenset[str],
        account_ids=None,
        warehouse_ids=None,
    ) -> Principal:
        actor.require("settings")
        if actor.role != "owner" and not sections & MARK_RIGHTS <= actor.sections:
            raise Forbidden("Назначить эти права ЧЗ может только владелец или сотрудник с такими правами")
        if actor.role not in {"owner", "admin"} or role == "owner" and actor.role != "owner":
            raise Forbidden("Недостаточно прав для создания сотрудника")
        if role not in ROLES or not sections <= SECTIONS:
            raise DomainError("Неизвестная роль или раздел")
        normalized, hashed = normalize_login(login), _password(password)
        try:
            with self.db.transaction() as tx:
                result = store.add_user(
                    tx,
                    login.strip(),
                    normalized,
                    hashed,
                    role,
                    SECTIONS if role == "owner" else sections,
                    account_ids,
                    warehouse_ids,
                )
                store.audit(tx, "user_created", actor.id, result.id)
                return result
        except IntegrityError as exc:
            raise Conflict("Этот логин уже занят") from exc

    def authenticate(self, login: str, password: str, address: str, previous: str | None) -> str | None:
        try:
            normalized = normalize_login(login)
        except DomainError:
            normalized = None
        secret = self.settings.secret_key.get_secret_value().encode()

        def key(value: str) -> str:
            return hmac.new(secret, value.encode(), hashlib.sha256).hexdigest()

        with self.db.transaction() as tx:
            exceeded = store.take_budget(
                tx,
                [
                    (key("login:" + (normalized or "<invalid>")), self.settings.login_limit),
                    (key("ip:" + address), self.settings.login_limit * 10),
                ],
                self.settings.login_window_seconds,
            )
        if exceeded:
            raise RateLimited("Слишком много попыток. Попробуйте позже")
        with self.db.transaction() as tx:
            user = store.find_user(tx, normalized) if normalized is not None else None
            stored = user.password_hash if user else _dummy_hash
            try:
                valid = len(password) <= 128 and (
                    legacy.verify(stored, password)
                    if stored.startswith("pbkdf2_sha256$")
                    else _hasher.verify(stored, password)
                )
            except (VerifyMismatchError, VerificationError, InvalidHashError):
                valid = False
            if not valid or not user or not user.active:
                store.audit(tx, "login_failed")
                return None
            if legacy.valid_hash(user.password_hash) or _hasher.check_needs_rehash(user.password_hash):
                user.password_hash = _hasher.hash(password)
            if previous and len(previous) <= 128 and previous.isascii():
                store.revoke(tx, _digest(previous))
            token = secrets.token_urlsafe(32)
            store.add_session(
                tx, user, _digest(token), secrets.token_urlsafe(32), self.settings.session_hours
            )
            store.audit(tx, "login_succeeded", user.id)
            return token

    def current(self, token: str | None) -> Authenticated | None:
        if not token or len(token) > 128 or not token.isascii():
            return None
        with self.db.transaction() as tx:
            return store.read_session(tx, _digest(token))

    def logout(self, token: str, current: Authenticated) -> None:
        with self.db.transaction() as tx:
            store.revoke(tx, _digest(token))
            store.audit(tx, "logout", current.user.id)

    def cleanup(self) -> None:
        with self.db.transaction() as tx:
            store.prune(tx)


__all__ = ["Identity", "Principal", "Authenticated", "ROLES", "SECTIONS", "SECTION_LABELS", "SectionList"]
