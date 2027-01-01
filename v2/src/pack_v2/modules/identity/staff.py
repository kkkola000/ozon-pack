"""Staff management with immediate session revocation and owner protection."""

from datetime import UTC, datetime

from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import IntegrityError

from pack_v2.infrastructure.models import AuditEvent
from pack_v2.shared.errors import Conflict, DomainError, Forbidden, NotFound

from . import repository as store
from .domain import ROLES, SECTIONS, may_manage, normalize_login, rights_snapshot
from .models import LoginSession, User, UserSection


def view(tx, actor, row, target=None):
    target = target or store.principal(tx, row)
    return {
        "id": str(row.id),
        "login": row.login,
        "role": row.role,
        "sections": sorted(target.sections),
        "account_ids": None if target.account_ids is None else sorted(map(str, target.account_ids)),
        "warehouse_ids": None if target.warehouse_ids is None else sorted(target.warehouse_ids),
        "active": row.active,
        "revision": row.auth_revision,
        "editable": may_manage(actor, target),
    }


def listing(identity, actor):
    actor.require("staff")
    with identity.db.transaction() as tx:
        return [
            view(tx, actor, row, target)
            for row in tx.scalars(select(User).order_by(User.created_at, User.id))
            if may_manage(actor, target := store.principal(tx, row))
        ]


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
    actor.require("staff")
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
            own = store.principal(tx, current)
            before = store.principal(tx, row)
            if not may_manage(own, before) or (own.role != "owner" and role != "packer"):
                raise Forbidden("Нет доступа к этому сотруднику или роли")
            previous = {**rights_snapshot(before), "active": row.active}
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
            if warehouse_ids is not ... or role == "owner":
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
            tx.flush()
            after = store.principal(tx, row)
            if not may_manage(own, after):
                raise Forbidden("Нельзя назначать права, кабинеты или склады вне своих полномочий")
            tx.add(
                AuditEvent(
                    actor_id=actor.id,
                    kind="staff_updated",
                    subject_id=row.id,
                    details={
                        "role": role,
                        "active": active,
                        "password_changed": bool(hashed),
                        "before": previous,
                        "after": {**rights_snapshot(after), "active": active},
                    },
                )
            )
            tx.flush()
            return view(tx, actor, row)
    except IntegrityError as error:
        raise Conflict("Этот логин уже занят") from error
