"""Role blueprints, security event summaries and revocation without exposing credentials."""

import unicodedata
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from pack_v2.infrastructure.models import AuditEvent
from pack_v2.shared.errors import Conflict, DomainError, Forbidden, NotFound

from .domain import SECTIONS
from .models import LoginSession, StaffTemplate, User

EVENTS = {
    "login_succeeded": "Вход выполнен",
    "login_failed": "Неуспешный вход",
    "logout": "Выход",
    "login_limited": "Достигнут лимит входов",
    "user_created": "Сотрудник добавлен",
    "staff_updated": "Данные сотрудника изменены",
    "owner_created": "Владелец создан",
    "session_revoked": "Сеанс завершён",
    "sessions_revoked": "Сеансы завершены",
    "template_created": "Шаблон создан",
    "template_updated": "Шаблон изменён",
    "template_deleted": "Шаблон удалён",
    "account_created": "Кабинет добавлен",
    "account_updated": "Кабинет изменён",
    "account_credentials_updated": "Данные доступа кабинета обновлены",
    "account_access_checked": "Проверка доступа к кабинету",
    "account_enabled": "Кабинет включён",
    "account_disabled": "Кабинет отключён",
    "commerce_changed": "Настройки 1С изменены",
    "http_error": "Ошибка HTTP",
}


RIGHTS_EVENTS = frozenset(
    {"staff_updated", "user_created", "template_updated", "template_created", "template_deleted"}
)


def owner(actor):
    if actor.role != "owner":
        raise Forbidden("Доступно только владельцу")


def locked_owner(tx, actor):
    owner(actor)
    tx.execute(text("SELECT pg_advisory_xact_lock(721047226)"))
    row = tx.get(User, actor.id, with_for_update=True)
    if not row or not row.active or row.role != "owner":
        raise Forbidden("Требуются права владельца")


def templates(db, actor):
    actor.require("staff")
    with db.transaction(actor) as tx:
        return [
            dict(id=str(v.id), title=v.title, revision=v.revision, sections=v.sections)
            for v in tx.scalars(select(StaffTemplate).order_by(StaffTemplate.normalized))
            if all(actor.can(s) for s in v.sections)
        ]


def change_template(db, actor, payload):
    owner(actor)
    title = " ".join(payload.title.split())
    key = unicodedata.normalize("NFKC", title).casefold()
    if not payload.remove and (not key or len(key) > 160 or not set(payload.sections) <= SECTIONS):
        raise DomainError("Проверьте название и права шаблона")
    try:
        with db.transaction(actor) as tx:
            locked_owner(tx, actor)
            if payload.id is None:
                if payload.remove or payload.revision is not None:
                    raise DomainError("Выберите шаблон")
                row = StaffTemplate(title=title, normalized=key, sections=sorted(payload.sections))
                tx.add(row)
                kind = "template_created"
                before = {}
            else:
                row = tx.get(StaffTemplate, payload.id, with_for_update=True)
                if not row or row.revision != payload.revision:
                    raise Conflict("Шаблон изменён. Обновите страницу")
                before = {"sections": row.sections, "title": row.title}
                if payload.remove:
                    tx.delete(row)
                    kind = "template_deleted"
                else:
                    row.title, row.normalized, row.sections = title, key, sorted(payload.sections)
                    row.revision += 1
                    kind = "template_updated"
            tx.flush()
            after = {} if payload.remove else {"title": title, "sections": row.sections}
            tx.add(
                AuditEvent(
                    kind=kind,
                    actor_id=actor.id,
                    subject_id=row.id,
                    details={"before": before, "after": after},
                )
            )
            return {"id": str(row.id), "revision": row.revision}
    except IntegrityError as exc:
        raise Conflict("Шаблон с этим названием уже существует") from exc


def valid(now):
    return (
        LoginSession.revoked_at.is_(None),
        LoginSession.expires_at > now,
        User.active.is_(True),
        User.auth_revision == LoginSession.auth_revision,
    )


def revoke(db, saved, payload):
    actor = saved.user
    owner(actor)
    now = datetime.now(UTC)
    with db.transaction(actor) as tx:
        locked_owner(tx, actor)
        if payload.session_id is None and not payload.all_others:
            raise DomainError("Укажите сеанс")
        if payload.session_id is not None and payload.all_others:
            raise DomainError("Выберите одно действие")
        stmt = update(LoginSession).where(
            LoginSession.id != saved.session_id,
            LoginSession.revoked_at.is_(None),
            LoginSession.expires_at > now,
        )
        if payload.session_id is not None:
            stmt = stmt.where(LoginSession.id == payload.session_id)
        if payload.user_id is not None:
            stmt = stmt.where(LoginSession.user_id == payload.user_id)
        ids = tx.scalars(stmt.values(revoked_at=now).returning(LoginSession.user_id)).all()
        if not ids and not payload.all_others:
            raise NotFound("Активный сеанс не найден")
        tx.add(
            AuditEvent(
                kind="sessions_revoked" if payload.all_others else "session_revoked",
                actor_id=actor.id,
                subject_id=payload.user_id if payload.all_others else ids[0],
                details={"count": len(ids)},
            )
        )
        return {"count": len(ids)}


def overview(db, saved, settings, *, rights_only=False):
    owner(saved.user)
    now = datetime.now(UTC)
    with db.transaction() as tx:
        sessions = [
            dict(
                id=str(s.id),
                uid=str(s.user_id),
                login=login,
                channel={"web": "Браузер", "mobile": "Мобильное приложение"}.get(s.channel, "—"),
                created=s.created_at,
                expires=s.expires_at,
                current=s.id == saved.session_id,
            )
            for s, login in tx.execute(
                select(LoginSession, User.login)
                .join(User, LoginSession.user_id == User.id)
                .where(*valid(now))
                .order_by(LoginSession.created_at.desc())
            )
        ]
        totals = dict(
            tx.execute(
                select(AuditEvent.kind, func.count())
                .where(
                    AuditEvent.created_at >= now - timedelta(minutes=15),
                    AuditEvent.kind.in_(["login_failed", "login_limited"]),
                )
                .group_by(AuditEvent.kind)
            ).all()
        )
        recent = tx.scalars(
            select(AuditEvent)
            .where(AuditEvent.kind.in_(RIGHTS_EVENTS if rights_only else EVENTS))
            .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
            .limit(100)
        ).all()
        people = {i for e in recent for i in (e.actor_id, e.subject_id) if i}
        names = dict(tx.execute(select(User.id, User.login).where(User.id.in_(people))).all())
        events = []
        for e in recent:
            data = e.details or {}
            delta = []
            if e.kind in RIGHTS_EVENTS:
                a, b = data.get("before", {}), data.get("after", {})
                if a or b:
                    for k, label in (
                        ("role", "Роль"),
                        ("active", "Активность"),
                        ("title", "Шаблон"),
                        ("sections", "Права"),
                        ("accounts", "Кабинеты"),
                        ("warehouses", "Склады"),
                    ):
                        if k in a or k in b:
                            if a.get(k, ...) != b.get(k, ...):
                                delta.append((label, k, a.get(k, "—"), b.get(k, "—")))
                if data.get("password_changed"):
                    delta.append(("Пароль", "password", "—", "Изменён"))
            status = data.get("status")
            label = EVENTS[e.kind]
            if e.kind == "http_error" and isinstance(status, int):
                label += f" {status}"
            if e.kind in ("session_revoked", "sessions_revoked"):
                label += f" · {data.get('count', 0)}"
            events.append(
                dict(
                    time=e.created_at,
                    actor=names.get(e.actor_id, "—"),
                    subject=names.get(e.subject_id, ""),
                    label=label,
                    delta=delta,
                )
            )
        return dict(
            sessions=sessions,
            rights_only=rights_only,
            events=events,
            failed=totals.get("login_failed", 0),
            limited=totals.get("login_limited", 0),
            purpose_count=len(settings.keyring),
            rotating=any(len(keys) > 1 for keys in settings.keyring.values()),
        )
