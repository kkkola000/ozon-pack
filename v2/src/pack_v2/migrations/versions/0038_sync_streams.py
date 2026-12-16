"""Independent delivery, pickup and received return schedules."""

import sqlalchemy as sa
from alembic import op

revision = "0038_sync_streams"
down_revision = "0037_reconciliation_marks"
branch_labels = None
depends_on = None

ACTIVE = "status IN ('queued','running','retrying')"
OLD_MODES = "'full','working','point','assembly','recent','period'"


def upgrade():
    op.drop_constraint("ck_order_syncs_mode", "order_syncs", schema="pack_v2")
    op.create_check_constraint("mode", "order_syncs", f"mode IN ({OLD_MODES},'delivery')", schema="pack_v2")
    op.create_index(
        "uq_order_syncs_delivery",
        "order_syncs",
        ["account_id"],
        unique=True,
        schema="pack_v2",
        postgresql_where=sa.text(f"{ACTIVE} AND mode='delivery'"),
    )
    op.add_column(
        "return_syncs",
        sa.Column("stream", sa.String(10), nullable=False, server_default="all"),
        schema="pack_v2",
    )
    op.create_check_constraint(
        "stream", "return_syncs", "stream IN ('all','pickup','received')", schema="pack_v2"
    )
    op.drop_index("uq_return_syncs_active", table_name="return_syncs", schema="pack_v2")
    op.create_index(
        "uq_return_syncs_active",
        "return_syncs",
        ["account_id", "stream"],
        unique=True,
        schema="pack_v2",
        postgresql_where=sa.text(f"{ACTIVE} AND day IS NULL"),
    )


def downgrade():
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS(SELECT FROM pack_v2.order_syncs WHERE mode='delivery') "
            "OR EXISTS(SELECT FROM pack_v2.return_syncs WHERE stream <> 'all')"
        )
    ):
        raise RuntimeError("Separate synchronization history exists; retain schema 0038_sync_streams")
    op.drop_index("uq_return_syncs_active", table_name="return_syncs", schema="pack_v2")
    op.create_index(
        "uq_return_syncs_active",
        "return_syncs",
        ["account_id"],
        unique=True,
        schema="pack_v2",
        postgresql_where=sa.text(f"{ACTIVE} AND day IS NULL"),
    )
    op.drop_constraint("ck_return_syncs_stream", "return_syncs", schema="pack_v2")
    op.drop_column("return_syncs", "stream", schema="pack_v2")
    op.drop_index("uq_order_syncs_delivery", table_name="order_syncs", schema="pack_v2")
    op.drop_constraint("ck_order_syncs_mode", "order_syncs", schema="pack_v2")
    op.create_check_constraint("mode", "order_syncs", f"mode IN ({OLD_MODES})", schema="pack_v2")
