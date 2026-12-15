from datetime import date, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from pack_v2.infrastructure.database import Base, Record

ACCOUNT = "pack_v2.marketplace_accounts.id"


class ReconciliationSync(Record, Base):
    __tablename__ = "reconciliation_syncs"
    account_id: Mapped[UUID] = mapped_column(ForeignKey(ACCOUNT))
    credential_revision: Mapped[int]
    job_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.jobs.id"), unique=True)
    requested_by: Mapped[UUID]
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="queued", server_default="queued")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pages: Mapped[int] = mapped_column(default=0, server_default="0")
    items: Mapped[int] = mapped_column(default=0, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        CheckConstraint("since <= until", name="period"),
        Index("ix_reconciliation_history", "account_id", "created_at"),
        Index(
            "uq_reconciliation_active",
            "account_id",
            unique=True,
            postgresql_where=text("status IN ('queued','running','retrying')"),
        ),
    )


class Posting(Base):
    __tablename__ = "reconciliation_postings"
    account_id: Mapped[UUID] = mapped_column(ForeignKey(ACCOUNT), primary_key=True)
    number: Mapped[str] = mapped_column(String(256), primary_key=True)
    state: Mapped[str] = mapped_column(String(40))
    source_status: Mapped[str] = mapped_column(Text)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sent_on: Mapped[date | None]
    products: Mapped[list] = mapped_column(JSONB)


class Statement(Base):
    __tablename__ = "reconciliation_statements"
    account_id: Mapped[UUID] = mapped_column(ForeignKey(ACCOUNT), primary_key=True)
    number: Mapped[str] = mapped_column(String(64), primary_key=True)
    issued_on: Mapped[date]
    since: Mapped[date]
    until: Mapped[date]
    digest: Mapped[str] = mapped_column(String(64))
    postings: Mapped[int]
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StatementLine(Base):
    __tablename__ = "reconciliation_lines"
    account_id: Mapped[UUID] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(String(256), primary_key=True)
    sku: Mapped[str] = mapped_column(String(64), primary_key=True)
    statement: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    article: Mapped[str] = mapped_column(Text)
    barcode: Mapped[str] = mapped_column(Text)
    sent_on: Mapped[date]
    sold: Mapped[int]
    returned: Mapped[int]
    version: Mapped[UUID] = mapped_column(default=uuid4, unique=True)
    sale_label: Mapped[str | None] = mapped_column(String(60))
    sale_color: Mapped[str | None] = mapped_column(String(5))
    return_label: Mapped[str | None] = mapped_column(String(60))
    return_color: Mapped[str | None] = mapped_column(String(5))
    __table_args__ = (
        ForeignKeyConstraint(
            ["account_id", "statement"],
            ["pack_v2.reconciliation_statements.account_id", "pack_v2.reconciliation_statements.number"],
            ondelete="CASCADE",
        ),
        CheckConstraint("sold >= 0 AND returned >= 0 AND (sold > 0 OR returned > 0)", name="amounts"),
        Index("ix_reconciliation_statement", "account_id", "statement"),
    )


class ManualStatus(Base):
    """A local note can outlive a reload of either source, but never creates an order."""

    __tablename__ = "reconciliation_marks"
    account_id: Mapped[UUID] = mapped_column(ForeignKey(ACCOUNT), primary_key=True)
    number: Mapped[str] = mapped_column(String(256), primary_key=True)
    sku: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(6), primary_key=True)
    label: Mapped[str] = mapped_column(String(60))
    color: Mapped[str] = mapped_column(String(5))
    version: Mapped[UUID] = mapped_column(default=uuid4)
    __table_args__ = (
        CheckConstraint("kind IN ('sale', 'return')", name="kind"),
        CheckConstraint("color IN ('green', 'blue', 'red')", name="color"),
    )
