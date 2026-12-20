"""Isolated CommerceML imports and read-only marketplace balances."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0040_commerce"
down_revision = "0039_staff_warehouses"
branch_labels = depends_on = None
schema = "pack_v2"


def upgrade():
    op.add_column("offers", sa.Column("balances", JSONB), schema=schema)
    op.create_table(
        "commerce_settings",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("config", JSONB, nullable=False),
        schema=schema,
    )
    op.create_table(
        "commerce_blocks",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("filename", sa.String(184), nullable=False),
        sa.Column("data", sa.LargeBinary, nullable=False),
        schema=schema,
    )
    op.create_table(
        "commerce_items",
        sa.Column("external_id", sa.String(256), primary_key=True),
        sa.Column("product_id", sa.Uuid, sa.ForeignKey("pack_v2.products.id")),
        sa.Column("offer_id", sa.Uuid, sa.ForeignKey("pack_v2.offers.id")),
        sa.Column("payload", JSONB, nullable=False),
        schema=schema,
    )
    for column in ("product_id", "offer_id"):
        op.create_index(f"ix_commerce_items_{column}", "commerce_items", [column], schema=schema)


def downgrade():
    op.drop_table("commerce_blocks", schema=schema)
    op.drop_table("commerce_items", schema=schema)
    op.drop_table("commerce_settings", schema=schema)
    op.drop_column("offers", "balances", schema=schema)
