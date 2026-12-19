from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from pack_v2.infrastructure.database import Base, Record


class ReturnSettings(Base):
    __tablename__ = "return_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    received_days: Mapped[int] = mapped_column(Integer, default=7, server_default="7")
    pickup_statuses: Mapped[list] = mapped_column(
        JSONB, default=lambda: ["ArrivedAtReturnPlace"], server_default='["ArrivedAtReturnPlace"]'
    )
    received_statuses: Mapped[list] = mapped_column(
        JSONB, default=lambda: ["ReceivedBySeller"], server_default='["ReceivedBySeller"]'
    )
    __table_args__ = (
        CheckConstraint("id = 1 AND revision >= 0 AND received_days BETWEEN 1 AND 365", name="configuration"),
    )


class ReturnSync(Record, Base):
    __tablename__ = "return_syncs"
    account_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.marketplace_accounts.id"))
    credential_revision: Mapped[int] = mapped_column(Integer)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.jobs.id"), unique=True)
    requested_by: Mapped[UUID | None]
    day: Mapped[date | None] = mapped_column(Date)
    stream: Mapped[str] = mapped_column(String(10), default="all", server_default="all")
    status: Mapped[str] = mapped_column(String(20), default="queued", server_default="queued")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pages: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    items: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("account_id", "id"),
        CheckConstraint(
            "status IN ('queued','running','retrying','succeeded','failed','stale')", name="status"
        ),
        CheckConstraint("pages >= 0 AND items >= 0 AND credential_revision >= 0", name="progress"),
        CheckConstraint("stream IN ('all','pickup','received')", name="stream"),
        Index(
            "uq_return_syncs_active",
            "account_id",
            "stream",
            unique=True,
            postgresql_where=text("status IN ('queued','running','retrying') AND day IS NULL"),
        ),
        Index(
            "uq_return_syncs_day",
            "account_id",
            unique=True,
            postgresql_where=text("status IN ('queued','running','retrying') AND day IS NOT NULL"),
        ),
    )


class ReturnActCounter(Base):
    __tablename__ = "return_act_counters"
    account_id: Mapped[UUID] = mapped_column(primary_key=True)
    received_day: Mapped[date] = mapped_column(primary_key=True)
    last_number: Mapped[int]


class ReturnAct(Record, Base):
    member_ids: Mapped[list[UUID]] = mapped_column(ARRAY(Uuid()), server_default="{}")
    __tablename__ = "return_acts"
    account_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.marketplace_accounts.id"))
    received_day: Mapped[date] = mapped_column(Date)
    sequence: Mapped[int] = mapped_column(Integer)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.users.id"))
    confirmed_by: Mapped[UUID | None] = mapped_column(ForeignKey("pack_v2.users.id"))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    __table_args__ = (
        UniqueConstraint("account_id", "id"),
        UniqueConstraint("account_id", "received_day", "sequence"),
        CheckConstraint("sequence > 0 AND revision >= 0", name="revision"),
    )


class ReturnRecord(Record, Base):
    __tablename__ = "return_records"
    account_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.marketplace_accounts.id"))
    external_id: Mapped[str] = mapped_column(String(256))
    posting_number: Mapped[str | None] = mapped_column(String(256))
    external_order_id: Mapped[str | None] = mapped_column(String(256))
    order_number: Mapped[str | None] = mapped_column(String(256))
    campaign_id: Mapped[str | None] = mapped_column(String(32))
    order_id: Mapped[UUID | None]
    shipment_id: Mapped[UUID | None]
    state: Mapped[str] = mapped_column(String(20))
    source_status: Mapped[str] = mapped_column(String(100))
    status_label: Mapped[str] = mapped_column(String(200))
    items: Mapped[list] = mapped_column(JSONB)
    barcodes: Mapped[list] = mapped_column(JSONB)
    place: Mapped[str | None] = mapped_column(String(500))
    reason: Mapped[str | None] = mapped_column(String(500))
    pickup_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    act_id: Mapped[UUID | None]
    last_run_id: Mapped[UUID]
    __table_args__ = (
        UniqueConstraint("account_id", "external_id"),
        UniqueConstraint("account_id", "id"),
        ForeignKeyConstraint(["account_id", "order_id"], ["pack_v2.orders.account_id", "pack_v2.orders.id"]),
        ForeignKeyConstraint(
            ["account_id", "shipment_id"], ["pack_v2.shipments.account_id", "pack_v2.shipments.id"]
        ),
        ForeignKeyConstraint(
            ["account_id", "act_id"], ["pack_v2.return_acts.account_id", "pack_v2.return_acts.id"]
        ),
        ForeignKeyConstraint(
            ["account_id", "last_run_id"], ["pack_v2.return_syncs.account_id", "pack_v2.return_syncs.id"]
        ),
        CheckConstraint("state IN ('pickup','received','transit','unknown','closed')", name="state"),
        Index("ix_return_records_queue", "account_id", "state", "received_at"),
    )


class ReturnActLine(Record, Base):
    __tablename__ = "return_act_lines"
    account_id: Mapped[UUID]
    act_id: Mapped[UUID]
    return_id: Mapped[UUID]
    source_line_id: Mapped[str] = mapped_column(String(200))
    name: Mapped[str] = mapped_column(String(500))
    article: Mapped[str | None] = mapped_column(String(256))
    quantity: Mapped[int] = mapped_column(Integer)
    scanned: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    decision: Mapped[str] = mapped_column(String(20), default="", server_default="")
    note: Mapped[str] = mapped_column(String(2000), default="", server_default="")
    marked_by: Mapped[UUID | None] = mapped_column(ForeignKey("pack_v2.users.id"))
    marked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    references: Mapped[list] = mapped_column(JSONB)
    posting_number: Mapped[str] = mapped_column(String(256))
    __table_args__ = (
        ForeignKeyConstraint(
            ["account_id", "act_id"], ["pack_v2.return_acts.account_id", "pack_v2.return_acts.id"]
        ),
        ForeignKeyConstraint(
            ["account_id", "return_id"], ["pack_v2.return_records.account_id", "pack_v2.return_records.id"]
        ),
        UniqueConstraint("act_id", "return_id", "source_line_id"),
        CheckConstraint("quantity > 0 AND scanned >= 0 AND scanned <= quantity", name="quantity"),
        CheckConstraint("decision IN ('','accepted','rejected')", name="decision"),
    )


class ReturnRelease(Record, Base):
    __tablename__ = "return_releases"
    account_id: Mapped[UUID]
    act_id: Mapped[UUID]
    order_id: Mapped[UUID]
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.users.id"))
    bindings: Mapped[list] = mapped_column(JSONB)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.jobs.id"), unique=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending")
    error: Mapped[str | None] = mapped_column(String(500))
    __table_args__ = (
        ForeignKeyConstraint(
            ["account_id", "act_id"], ["pack_v2.return_acts.account_id", "pack_v2.return_acts.id"]
        ),
        ForeignKeyConstraint(["account_id", "order_id"], ["pack_v2.orders.account_id", "pack_v2.orders.id"]),
        UniqueConstraint("act_id", "order_id"),
        CheckConstraint("status IN ('pending','applied','failed')", name="status"),
    )


class ReturnCommand(Base):
    __tablename__ = "return_commands"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.users.id"), primary_key=True)
    command_id: Mapped[UUID] = mapped_column(primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    act_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.return_acts.id"))
    result: Mapped[dict] = mapped_column(JSONB)
