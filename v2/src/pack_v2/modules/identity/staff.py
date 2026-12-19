"""Staff management with immediate session revocation and owner protection."""

from datetime import UTC, datetime

from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError

from pack_v2.infrastructure.models import AuditEvent
from pack_v2.shared.errors import Conflict, DomainError, Forbidden, NotFound

from . import repository as store
from .domain import MARK_RIGHTS, ROLES, SECTIONS, normalize_login
from .models import LoginSession, User, UserSection


def view(tx, actor, row):
    target = store.principal(tx, row)
    return {
        "id": str(row.id),
        "login": row.login,
        "role": row.role,
        "sections": sorted(target.sections),
        "account_ids": None if target.account_ids is None else sorted(map(str, target.account_ids)),
        "warehouse_ids": None if target.warehouse_ids is None else sorted(target.warehouse_ids),
        "active": row.active,
        "revision": row.auth_revision,
        "editable": actor.role == "owner"
        or (row.role != "owner" and (target.sections & MARK_RIGHTS) <= actor.sections),
    }


def listing(identity, actor):
    actor.require("settings")
    with identity.db.transaction() as tx:
        return [view(tx, actor, row) for row in tx.scalars(select(User).order_by(User.created_at, User.id))]


def edit(
    identity,
    actor,
    user_id,
    revision,
    *,
    login,
    role,
    sections,
    active,
    password,
    account_ids=...,
    warehouse_ids=...,
):
    actor.require("settings")
    if role not in ROLES or not sections <= SECTIONS:
        raise DomainError("Проверьте роль и доступные разделы")
    hashed = None
    if password:
        from .public import _password

        hashed = _password(password)
    try:
        with identity.db.transaction() as tx:
            tx.execute(text("SELECT pg_advisory_xact_lock(721047226)"))
            current = tx.get(User, actor.id, with_for_update=True)
            if not current or not current.active or current.role not in ("owner", "admin"):
                raise Forbidden("Нет доступа к управлению сотрудниками")
            row = tx.get(User, user_id, with_for_update=True)
            if not row:
                raise NotFound("Сотрудник не найден")
            if current.role != "owner" and (row.role == "owner" or role == "owner"):
                raise Forbidden("Управление владельцем доступно только владельцу")
            if current.role != "owner":
                own = store.principal(tx, current)
                own.require("settings")
                before = store.principal(tx, row)
                if not ((before.sections | sections) & MARK_RIGHTS) <= own.sections:
                    raise Forbidden(
                        "Управление этими правами ЧЗ доступно владельцу или сотруднику с такими правами"
                    )
            if row.auth_revision != revision:
                raise Conflict("Данные сотрудника изменились. Обновите страницу")
            if row.id == actor.id and (not active or role != row.role):
                raise Conflict("Нельзя отключить себя или изменить собственную роль")
            if row.role == "owner" and (not active or role != "owner"):
                others = tx.scalar(
                    select(User.id).where(User.role == "owner", User.active.is_(True), User.id != row.id)
                )
                if not others:
                    raise Conflict("В панели должен оставаться активный владелец")
            normalized = normalize_login(login)
            row.login, row.normalized_login, row.role, row.active = login.strip(), normalized, role, active
            if role == "owner":
                sections = SECTIONS
                account_ids = None
            if account_ids is not ...:
                store.set_accounts(tx, row, account_ids)
            if warehouse_ids is not ... or role in ("owner", "admin"):
                store.set_warehouses(tx, row, None if warehouse_ids is ... else warehouse_ids)
            elif account_ids is not ... and account_ids is not None and row.warehouse_ids is not None:
                row.warehouse_ids = [
                    key for key in row.warehouse_ids if key.partition(":")[0] in set(map(str, account_ids))
                ]
            if hashed:
                row.password_hash = hashed
            row.auth_revision += 1
            tx.execute(delete(UserSection).where(UserSection.user_id == row.id))
            tx.add_all(UserSection(user_id=row.id, section=s) for s in sorted(sections))
            tx.execute(
                update(LoginSession)
                .where(LoginSession.user_id == row.id, LoginSession.revoked_at.is_(None))
                .values(revoked_at=datetime.now(UTC))
            )
            tx.add(
                AuditEvent(
                    actor_id=actor.id,
                    kind="staff_updated",
                    subject_id=row.id,
                    details={"role": role, "active": active, "password_changed": bool(hashed)},
                )
            )
            tx.flush()
            return view(tx, actor, row)
    except IntegrityError as error:
        raise Conflict("Этот логин уже занят") from error
