from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from pack_v2.infrastructure.database import Base
from pack_v2.infrastructure.models import AuditEvent
from pack_v2.shared.errors import DomainError

from .domain import SECTIONS, Authenticated, Principal
from .models import LoginBudget, LoginSession, User, UserAccount, UserSection


def principal(session: Session, user: User) -> Principal:
    sections = session.scalars(select(UserSection.section).where(UserSection.user_id == user.id))
    accounts = (
        None
        if user.all_accounts or user.role == "owner"
        else frozenset(session.scalars(select(UserAccount.account_id).where(UserAccount.user_id == user.id)))
    )
    return Principal(
        user.id,
        user.login,
        user.role,
        SECTIONS if user.role == "owner" else frozenset(sections),
        accounts,
        None if user.role == "owner" or user.warehouse_ids is None else frozenset(user.warehouse_ids),
    )


def set_accounts(session, user, account_ids):
    if user.role == "owner":
        account_ids = None
    if account_ids is not None:
        accounts = Base.metadata.tables["pack_v2.marketplace_accounts"]
        existing = set(
            session.scalars(
                select(accounts.c.id).where(accounts.c.id.in_(account_ids)).with_for_update(read=True)
            )
        )
        if existing != set(account_ids) or len(existing) != len(account_ids):
            raise DomainError("Проверьте выбранные кабинеты")
    user.all_accounts = account_ids is None
    session.execute(delete(UserAccount).where(UserAccount.user_id == user.id))
    session.add_all(UserAccount(user_id=user.id, account_id=a) for a in account_ids or ())


def warehouse_choices(session):
    shipments = Base.metadata.tables["pack_v2.shipments"].c
    directory = Base.metadata.tables["pack_v2.market_warehouses"].c
    choices = {}
    for aid, wid, name in session.execute(
        select(shipments.account_id, shipments.warehouse_id, shipments.warehouse_name).distinct()
    ):
        if not wid:
            continue
        key = f"{aid}:id:{wid}"
        if key not in choices or name and name != wid:
            choices[key] = (aid, name or wid)
    for aid, wid, name in session.execute(
        select(directory.account_id, directory.warehouse_id, directory.name)
    ):
        choices[f"{aid}:id:{wid}"] = (aid, name)
    grouped = {}
    for key, (aid, name) in sorted(choices.items(), key=lambda entry: (entry[1][1].casefold(), entry[0])):
        grouped.setdefault(aid, []).append({"key": key, "name": name})
    return grouped


def set_warehouses(session, user, values):
    if user.role == "owner" or values is None:
        user.warehouse_ids = None
        return
    if not values:
        user.warehouse_ids = []
        return
    session.flush()
    allowed = principal(session, user).account_ids
    choices = {
        item["key"]
        for aid, rows in warehouse_choices(session).items()
        if allowed is None or aid in allowed
        for item in rows
    }
    if not set(values) <= choices or len(values) != len(set(values)):
        raise DomainError("Проверьте выбранные склады и кабинеты")
    user.warehouse_ids = sorted(values)


def find_user(session: Session, normalized: str) -> User | None:
    return session.scalar(select(User).where(User.normalized_login == normalized))


def lock_bootstrap(session: Session) -> bool:
    session.execute(text("SELECT pg_advisory_xact_lock(721047226)"))
    return session.scalar(select(User.id).where(User.role == "owner")) is not None


def add_user(
    session: Session,
    login: str,
    normalized: str,
    password_hash: str,
    role: str,
    sections: frozenset[str],
    account_ids=None,
    warehouse_ids=None,
) -> Principal:
    user = User(login=login, normalized_login=normalized, password_hash=password_hash, role=role)
    session.add(user)
    session.flush()
    set_accounts(session, user, account_ids)
    set_warehouses(session, user, warehouse_ids)
    session.add_all(UserSection(user_id=user.id, section=s) for s in sorted(sections))
    session.flush()
    return principal(session, user)


def audit(session: Session, kind: str, actor_id: UUID | None = None, subject_id: UUID | None = None) -> None:
    session.add(AuditEvent(kind=kind, actor_id=actor_id, subject_id=subject_id))


def take_budget(session: Session, keys: list[tuple[str, int]], window: int) -> bool:
    now = datetime.now(UTC)
    exceeded = False
    for key, limit in sorted(keys):
        query = insert(LoginBudget).values(key=key, started_at=now, attempts=1)
        from sqlalchemy import case

        fresh = LoginBudget.started_at <= now - timedelta(seconds=window)
        query = query.on_conflict_do_update(
            index_elements=[LoginBudget.key],
            set_={
                "started_at": case((fresh, now), else_=LoginBudget.started_at),
                "attempts": case((fresh, 1), else_=LoginBudget.attempts + 1),
            },
        ).returning(LoginBudget.attempts)
        exceeded |= session.scalar(query) > limit
    return exceeded


def revoke(session: Session, digest: str) -> None:
    session.execute(
        update(LoginSession)
        .where(LoginSession.token_digest == digest, LoginSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC))
    )


def read_session(session: Session, digest: str) -> Authenticated | None:
    result = session.execute(
        select(LoginSession, User)
        .join(User, User.id == LoginSession.user_id)
        .where(
            LoginSession.token_digest == digest,
            LoginSession.revoked_at.is_(None),
            LoginSession.expires_at > datetime.now(UTC),
            User.active.is_(True),
            LoginSession.auth_revision == User.auth_revision,
        )
    ).one_or_none()
    if not result:
        return None
    saved, user = result
    return Authenticated(principal(session, user), saved.id, saved.csrf_token)


def add_session(session: Session, user: User, digest: str, csrf: str, hours: int, channel: str) -> None:
    session.add(
        LoginSession(
            user_id=user.id,
            channel=channel,
            token_digest=digest,
            csrf_token=csrf,
            auth_revision=user.auth_revision,
            expires_at=datetime.now(UTC) + timedelta(hours=hours),
        )
    )


def prune(session: Session) -> None:
    now = datetime.now(UTC)
    session.execute(delete(LoginSession).where(LoginSession.expires_at < now - timedelta(days=7)))
    session.execute(delete(LoginBudget).where(LoginBudget.started_at < now - timedelta(days=1)))
