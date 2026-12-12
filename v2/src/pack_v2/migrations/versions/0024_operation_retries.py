"""Bounded Ozon retries only after an explicit ship_failed observation."""

import sqlalchemy as sa
from alembic import op

revision = "0024_operation_retries"
down_revision = "0023_return_settings"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "order_operations",
        sa.Column("send_count", sa.Integer(), nullable=False, server_default="0"),
        schema="pack_v2",
    )
    op.execute(sa.text("UPDATE pack_v2.order_operations SET send_count=1 WHERE started_at IS NOT NULL"))
    op.create_check_constraint("send_count", "order_operations", "send_count >= 0", schema="pack_v2")


def downgrade():
    op.drop_constraint("ck_order_operations_send_count", "order_operations", schema="pack_v2")
    op.drop_column("order_operations", "send_count", schema="pack_v2")
