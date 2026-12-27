from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from pack_v2.infrastructure.database import Base, Record


class ReportSettings(Base):
    __tablename__ = "report_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    cutoff: Mapped[str] = mapped_column(String(5), default="18:00", server_default="18:00")
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    __table_args__ = (
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("cutoff ~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'", name="cutoff"),
    )


class ShipmentCompletion(Record, Base):
    __tablename__ = "shipment_completions"
    session_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.assembly_sessions.id"), unique=True)
    account_id: Mapped[UUID]
    order_id: Mapped[UUID]
    shipment_id: Mapped[UUID]
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.users.id"))
    report_day: Mapped[date] = mapped_column(Date, index=True)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    posting_number: Mapped[str] = mapped_column(String(256))
    account_title: Mapped[str] = mapped_column(String(160))
    marketplace: Mapped[str] = mapped_column(String(20))
    warehouse: Mapped[str | None] = mapped_column(String(500))
    items: Mapped[list] = mapped_column(JSONB)
    __table_args__ = (
        ForeignKeyConstraint(["account_id", "order_id"], ["pack_v2.orders.account_id", "pack_v2.orders.id"]),
        ForeignKeyConstraint(
            ["account_id", "shipment_id"], ["pack_v2.shipments.account_id", "pack_v2.shipments.id"]
        ),
        Index("ix_shipment_completions_day_account", "report_day", "account_id"),
    )


class OzonPrice(Base):
    __tablename__ = "ozon_prices"
    account_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.marketplace_accounts.id"), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    article: Mapped[str] = mapped_column(String(256))
    name: Mapped[str] = mapped_column(String(500))
    values_json: Mapped[dict] = mapped_column(JSONB)
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SelectRates(Base):
    __tablename__ = "ozon_select_rates"
    account_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.marketplace_accounts.id"), primary_key=True)
    rows: Mapped[list] = mapped_column(JSONB)
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
