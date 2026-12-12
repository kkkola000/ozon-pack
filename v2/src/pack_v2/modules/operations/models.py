from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, LargeBinary, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from pack_v2.infrastructure.database import Base, Record


class Operation(Record, Base):
    __tablename__ = "order_operations"
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.users.id"))
    account_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.marketplace_accounts.id"))
    shipment_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.shipments.id"))
    action: Mapped[str] = mapped_column(String(16))
    credential_revision: Mapped[int] = mapped_column(Integer)
    source_revision: Mapped[int] = mapped_column(Integer)
    basis: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="queued", server_default="queued")
    job_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.jobs.id"), unique=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    encrypted_confirmation: Mapped[bytes | None] = mapped_column(LargeBinary)
    send_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    preparation: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(500))
    __table_args__ = (
        CheckConstraint("action IN ('ready','dispatch','labels','reset','receive','reject')", name="action"),
        CheckConstraint("send_count >= 0", name="send_count"),
        CheckConstraint(
            "status IN ('queued','checking','uncertain','succeeded','failed','stale')", name="status"
        ),
        Index(
            "uq_order_operation_pending",
            "shipment_id",
            unique=True,
            postgresql_where=text("status IN ('queued','checking','uncertain')"),
        ),
    )


class OperationCommand(Base):
    __tablename__ = "order_operation_commands"
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.users.id"), primary_key=True)
    command_id: Mapped[UUID] = mapped_column(primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    operations: Mapped[list] = mapped_column(JSONB)
