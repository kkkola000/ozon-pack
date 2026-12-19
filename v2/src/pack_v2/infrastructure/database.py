from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, MetaData, create_engine, func, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from pack_v2.shared.errors import Forbidden

from .config import Settings

SCHEMA = "pack_v2"
# The request dependency establishes this before sync endpoints enter a worker thread.
warehouse_scope: ContextVar[UUID | None] = ContextVar("warehouse_scope", default=None)
employee_scope: ContextVar[UUID | None] = ContextVar("employee_scope", default=None)


class Base(DeclarativeBase):
    metadata = MetaData(
        schema=SCHEMA,
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        },
    )


class Record:
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Database:
    def __init__(self, settings: Settings):
        self.engine = create_engine(
            settings.database_url.get_secret_value(),
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=5,
            hide_parameters=True,
            connect_args={
                "connect_timeout": 5,
                "options": "-c search_path=public -c statement_timeout=10000",
            },
        )
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)

    @contextmanager
    def transaction(self, actor=None) -> Iterator[Session]:
        with self.sessions.begin() as session:
            employee = employee_scope.get()
            if employee is None and actor is not None and actor.account_ids is not None:
                employee = actor.id
            if employee is not None:
                # SET LOCAL cannot survive commit, rollback or a pooled connection checkout.
                active = session.execute(
                    text(
                        "SELECT set_config('pack_v2.employee', :employee, true), "
                        "row_security_active('pack_v2.marketplace_accounts'::regclass)"
                    ),
                    {"employee": str(employee)},
                ).one()[1]
                if not active:
                    raise Forbidden(
                        "Для ограничения кабинетов нужна роль PostgreSQL с активными политиками доступа"
                    )
            warehouse_user = warehouse_scope.get()
            if warehouse_user is None and actor is not None and actor.warehouse_ids is not None:
                warehouse_user = actor.id
            if warehouse_user is not None:
                active = session.execute(
                    text(
                        "SELECT set_config('pack_v2.warehouse_user', :employee, true), "
                        "row_security_active('pack_v2.shipments'::regclass)"
                    ),
                    {"employee": str(warehouse_user)},
                ).one()[1]
                if not active:
                    raise Forbidden(
                        "Для ограничения складов нужна роль PostgreSQL с активными политиками доступа"
                    )
            yield session

    def close(self) -> None:
        self.engine.dispose()
