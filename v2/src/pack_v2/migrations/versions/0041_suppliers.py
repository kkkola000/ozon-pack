"""Supplier price lists, separate from marketplace catalog data."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0041_suppliers"
down_revision = "0040_commerce"
branch_labels = depends_on = None
schema = "pack_v2"


def upgrade():
    op.create_table(
        "suppliers",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("config", JSONB, nullable=False),
        sa.Column("link", sa.LargeBinary),
        sa.Column("due", sa.DateTime(timezone=True)),
        sa.Column("revision", sa.Uuid, nullable=False),
        schema=schema,
    )
    op.create_table(
        "supplier_lines",
        sa.Column("supplier", sa.Uuid, sa.ForeignKey("pack_v2.suppliers.id"), primary_key=True),
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("target", sa.Uuid),
        sa.Column("manual", sa.Boolean, nullable=False),
        sa.Column("data", JSONB, nullable=False),
        schema=schema,
    )
    op.create_index("ix_supplier_lines_target", "supplier_lines", ["target"], schema=schema)


def downgrade():
    op.drop_table("supplier_lines", schema=schema)
    op.drop_table("suppliers", schema=schema)
