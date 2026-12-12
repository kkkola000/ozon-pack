"""Persist native bulk splitting intent independently of physical assembly."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0027_bulk_preparation"
down_revision = "0026_assembly_refresh"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "order_operations",
        sa.Column("preparation", postgresql.JSONB(), nullable=False, server_default="{}"),
        schema="pack_v2",
    )


def downgrade():
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS(SELECT 1 FROM pack_v2.order_operations WHERE preparation <> '{}'::jsonb)")
    ):
        raise RuntimeError("Native preparation history exists; retain schema 0027_bulk_preparation")
    op.drop_column("order_operations", "preparation", schema="pack_v2")
