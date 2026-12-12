"""Keep operator queue refreshes independent of scheduled order reconciliation."""

import sqlalchemy as sa
from alembic import op

revision = "0026_assembly_refresh"
down_revision = "0025_a4_printing"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint("ck_order_syncs_mode", "order_syncs", schema="pack_v2")
    op.create_check_constraint(
        "mode", "order_syncs", "mode IN ('full','working','point','assembly')", schema="pack_v2"
    )
    op.drop_index("uq_order_syncs_active", table_name="order_syncs", schema="pack_v2")
    op.create_index(
        "uq_order_syncs_active",
        "order_syncs",
        ["account_id"],
        unique=True,
        schema="pack_v2",
        postgresql_where=sa.text("status IN ('queued','running','retrying') AND mode IN ('full','working')"),
    )
    op.create_index(
        "uq_order_syncs_assembly",
        "order_syncs",
        ["account_id"],
        unique=True,
        schema="pack_v2",
        postgresql_where=sa.text("status IN ('queued','running','retrying') AND mode='assembly'"),
    )
    op.create_index(
        "ix_order_syncs_retry",
        "order_syncs",
        ["account_id", "credential_revision", "retry_at"],
        schema="pack_v2",
        postgresql_where=sa.text("retry_at IS NOT NULL"),
    )


def downgrade():
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS(SELECT 1 FROM pack_v2.order_syncs WHERE mode='assembly')")
    ):
        raise RuntimeError("Assembly refresh history exists; retain schema 0026_assembly_refresh")
    op.drop_index("ix_order_syncs_retry", table_name="order_syncs", schema="pack_v2")
    op.drop_index("uq_order_syncs_assembly", table_name="order_syncs", schema="pack_v2")
    op.drop_index("uq_order_syncs_active", table_name="order_syncs", schema="pack_v2")
    op.create_index(
        "uq_order_syncs_active",
        "order_syncs",
        ["account_id"],
        unique=True,
        schema="pack_v2",
        postgresql_where=sa.text("status IN ('queued','running','retrying') AND mode <> 'point'"),
    )
    op.drop_constraint("ck_order_syncs_mode", "order_syncs", schema="pack_v2")
    op.create_check_constraint("mode", "order_syncs", "mode IN ('full','working','point')", schema="pack_v2")
