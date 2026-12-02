"""Track immutable imports and preserve legacy reports/acts as encrypted history."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0022_legacy_import"
down_revision = "0021_return_history"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "legacy_imports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("source_name", sa.String(128), nullable=False, unique=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("pack_v2.users.id"), nullable=False),
        sa.Column("report", pg.JSONB(), nullable=False),
        schema="pack_v2",
    )
    op.create_table(
        "legacy_archive",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("import_id", sa.Uuid(), sa.ForeignKey("pack_v2.legacy_imports.id"), nullable=False),
        sa.Column("category", sa.String(40), nullable=False),
        sa.Column("external_id", sa.String(256), nullable=False),
        sa.Column("encrypted_values", sa.LargeBinary(), nullable=False),
        sa.UniqueConstraint("import_id", "category", "external_id"),
        schema="pack_v2",
    )
    op.create_index(
        "ix_legacy_archive_category", "legacy_archive", ["category", "created_at"], schema="pack_v2"
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT 1 FROM pack_v2.legacy_imports)")):
        raise RuntimeError("Imported legacy history exists; retain schema 0022_legacy_import")
    op.drop_table("legacy_archive", schema="pack_v2")
    op.drop_table("legacy_imports", schema="pack_v2")
