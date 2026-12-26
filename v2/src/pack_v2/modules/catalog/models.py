from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from pack_v2.infrastructure.database import Base, Record


class Product(Record, Base):
    __tablename__ = "products"
    name: Mapped[str] = mapped_column(String(500))
    article: Mapped[str | None] = mapped_column(String(200))
    archived: Mapped[bool] = mapped_column(default=False, server_default="false")
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    main_offer_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("pack_v2.offers.id", use_alter=True, name="fk_products_main_offer_id_offers")
    )
    use_source_name: Mapped[bool] = mapped_column(default=False, server_default="false")
    use_source_article: Mapped[bool] = mapped_column(default=False, server_default="false")
    composition_kind: Mapped[str] = mapped_column(String(16), default="ordinary", server_default="ordinary")
    composition_active: Mapped[bool] = mapped_column(default=False, server_default="false")
    merged_into_id: Mapped[UUID | None] = mapped_column(ForeignKey("pack_v2.products.id"), index=True)
    __table_args__ = (
        CheckConstraint("composition_kind IN ('ordinary','set','kit')", name="composition_kind"),
        CheckConstraint("revision >= 0", name="revision"),
    )


class Offer(Record, Base):
    auto_match_disabled: Mapped[bool] = mapped_column(default=False, server_default="false")
    balances: Mapped[dict | None] = mapped_column(JSONB)
    __tablename__ = "offers"
    account_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.marketplace_accounts.id"), index=True)
    product_id: Mapped[UUID | None] = mapped_column(ForeignKey("pack_v2.products.id"), index=True)
    name: Mapped[str] = mapped_column(String(500))
    article: Mapped[str | None] = mapped_column(String(256))
    image_url: Mapped[str | None] = mapped_column(String(4096))
    archived: Mapped[bool | None]
    marking_declared: Mapped[bool | None]
    source_present: Mapped[bool] = mapped_column(default=True, server_default="true")
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_run_id: Mapped[UUID | None]
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    __table_args__ = (
        UniqueConstraint("account_id", "id"),
        ForeignKeyConstraint(
            ["account_id", "last_seen_run_id"],
            ["pack_v2.catalog_syncs.account_id", "pack_v2.catalog_syncs.id"],
        ),
        Index("ix_offers_listing", "created_at", "id"),
        Index("ix_offers_account_listing", "account_id", "created_at", "id"),
    )


class OfferRef(Base):
    __tablename__ = "offer_refs"
    account_id: Mapped[UUID] = mapped_column(primary_key=True)
    offer_id: Mapped[UUID] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(String(256), primary_key=True)
    __table_args__ = (
        ForeignKeyConstraint(["account_id", "offer_id"], ["pack_v2.offers.account_id", "pack_v2.offers.id"]),
        Index(
            "uq_offer_refs_identity",
            "account_id",
            "kind",
            "value",
            unique=True,
            postgresql_where=text("kind <> 'market_sku'"),
        ),
        Index("ix_offer_refs_offer", "offer_id"),
        Index("ix_offer_refs_value", "value"),
    )


class CodeFields:
    kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    value: Mapped[str] = mapped_column(String(512), primary_key=True)
    origin: Mapped[str] = mapped_column(String(40))


class ProductCode(CodeFields, Base):
    __tablename__ = "product_codes"
    product_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.products.id"), primary_key=True)
    __table_args__ = (Index("ix_product_codes_value", "value"),)


class OfferCode(CodeFields, Base):
    __tablename__ = "offer_codes"
    offer_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.offers.id"), primary_key=True)
    __table_args__ = (Index("ix_offer_codes_value", "value"), Index("ix_offer_codes_offer", "offer_id"))


class ProductComponent(Base):
    __tablename__ = "product_components"
    product_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.products.id"), primary_key=True)
    part_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    component_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.products.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    __table_args__ = (
        CheckConstraint("quantity > 0", name="quantity"),
        CheckConstraint("product_id <> component_id", name="not_self"),
    )


class CatalogSync(Record, Base):
    __tablename__ = "catalog_syncs"
    account_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.marketplace_accounts.id"))
    credential_revision: Mapped[int] = mapped_column(Integer)
    job_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.jobs.id"), unique=True)
    requested_by: Mapped[UUID | None]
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
        Index("ix_catalog_syncs_history", "account_id", "created_at"),
        Index(
            "uq_catalog_syncs_active",
            "account_id",
            unique=True,
            postgresql_where=text("status IN ('queued','running','retrying')"),
        ),
    )


class LinkSkip(Base):
    __tablename__ = "catalog_link_skips"
    article: Mapped[str] = mapped_column(String(256), primary_key=True)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))


class CatalogCommand(Base):
    __tablename__ = "catalog_commands"
    command_id: Mapped[UUID] = mapped_column(primary_key=True)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.users.id"), index=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    outcome: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))


class CommerceSettings(Base):
    __tablename__ = "commerce_settings"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    config: Mapped[dict] = mapped_column(JSONB)


class CommerceBlock(Base):
    __tablename__ = "commerce_blocks"
    source_id: Mapped[int] = mapped_column(default=1, server_default="1")
    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String(184))
    data: Mapped[bytes]


class CommerceItem(Base):
    __tablename__ = "commerce_items"
    source_id: Mapped[int] = mapped_column(
        primary_key=True, default=1, server_default="1", autoincrement=False
    )
    present: Mapped[bool] = mapped_column(default=True, server_default="true")
    external_id: Mapped[str] = mapped_column(String(256), primary_key=True)
    product_id: Mapped[UUID | None] = mapped_column(ForeignKey("pack_v2.products.id"), index=True)
    offer_id: Mapped[UUID | None] = mapped_column(ForeignKey("pack_v2.offers.id"), index=True)
    payload: Mapped[dict] = mapped_column(JSONB)


class Supplier(Base):
    __tablename__ = "suppliers"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(160))
    config: Mapped[dict] = mapped_column(JSONB)
    link: Mapped[bytes | None]
    due: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revision: Mapped[UUID]


class SupplierLine(Base):
    __tablename__ = "supplier_lines"
    supplier: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.suppliers.id"), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    target: Mapped[UUID | None] = mapped_column(index=True)
    manual: Mapped[bool]
    data: Mapped[dict] = mapped_column(JSONB)


class StockNorm(Base):
    __tablename__ = "stock_norms"
    # Same local product or standalone offer ID as SupplierLine.target.
    target: Mapped[UUID] = mapped_column(primary_key=True)
    quantity: Mapped[int] = mapped_column(Integer, CheckConstraint("quantity >= 0", name="nonnegative_norm"))


class SupplyArchive(Base):
    __tablename__ = "supply_archive"
    target: Mapped[UUID] = mapped_column(primary_key=True)
    automatic: Mapped[bool] = mapped_column(default=False, server_default="false")


class Showcase(Base):
    __tablename__ = "showcases"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    title: Mapped[str]
    config: Mapped[dict] = mapped_column(JSONB)
    pin_hash: Mapped[str]
    failures: Mapped[int] = mapped_column(default=0)
    retry_at: Mapped[int] = mapped_column(default=0)


class MatchPending(Base):
    __tablename__ = "catalog_match_pending"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
