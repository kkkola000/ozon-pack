"""Keep manual order refresh windows separate from scheduled reconciliation."""

import sqlalchemy as sa
from alembic import op

revision = "0028_order_refresh"
down_revision = "0027_bulk_preparation"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint("ck_order_syncs_mode", "order_syncs", schema="pack_v2")
    op.create_check_constraint(
        "mode",
        "order_syncs",
        "mode IN ('full','working','point','assembly','recent','period')",
        schema="pack_v2",
    )
    op.create_index(
        "uq_order_syncs_refresh",
        "order_syncs",
        ["account_id"],
        unique=True,
        schema="pack_v2",
        postgresql_where=sa.text("status IN ('queued','running','retrying') AND mode IN ('recent','period')"),
    )


def downgrade():
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS(SELECT 1 FROM pack_v2.order_syncs WHERE mode IN ('recent','period'))")
    ):
        raise RuntimeError("Manual refresh history exists; retain schema 0028_order_refresh")
    op.drop_index("uq_order_syncs_refresh", table_name="order_syncs", schema="pack_v2")
    op.drop_constraint("ck_order_syncs_mode", "order_syncs", schema="pack_v2")
    op.create_check_constraint(
        "mode", "order_syncs", "mode IN ('full','working','point','assembly')", schema="pack_v2"
    )
