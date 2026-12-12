"""Persist the report blocks and their total formulas."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0033_economics_blocks"
down_revision = "0032_economics_reports"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "economics_reports",
        sa.Column("blocks", JSONB(), nullable=False, server_default="[]"),
        schema="pack_v2",
    )


def downgrade():
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM pack_v2.economics_reports WHERE blocks <> '[]'::jsonb)")
    ):
        raise RuntimeError("Saved economics blocks require schema 0033_economics_blocks")
    op.drop_column("economics_reports", "blocks", schema="pack_v2")
