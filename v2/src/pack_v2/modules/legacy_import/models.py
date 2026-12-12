from uuid import UUID

from sqlalchemy import ForeignKey, Index, LargeBinary, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from pack_v2.infrastructure.database import Base, Record


class LegacyImport(Record, Base):
    __tablename__ = "legacy_imports"
    source_name: Mapped[str] = mapped_column(String(128), unique=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.users.id"))
    report: Mapped[dict] = mapped_column(JSONB)


class LegacyArchive(Record, Base):
    __tablename__ = "legacy_archive"
    import_id: Mapped[UUID] = mapped_column(ForeignKey("pack_v2.legacy_imports.id"))
    category: Mapped[str] = mapped_column(String(40))
    external_id: Mapped[str] = mapped_column(String(256))
    encrypted_values: Mapped[bytes] = mapped_column(LargeBinary)
    __table_args__ = (
        UniqueConstraint("import_id", "category", "external_id"),
        Index("ix_legacy_archive_category", "category", "created_at"),
    )
