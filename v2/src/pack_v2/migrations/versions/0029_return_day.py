"""Persist manual return days separately from scheduled refreshes."""

import sqlalchemy as sa
from alembic import op

revision = "0029_return_day"
down_revision = "0028_order_refresh"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("return_syncs", sa.Column("day", sa.Date(), nullable=True), schema="pack_v2")
    op.drop_index("uq_return_syncs_active", table_name="return_syncs", schema="pack_v2")
    for name, predicate in (
        ("uq_return_syncs_active", "day IS NULL"),
        ("uq_return_syncs_day", "day IS NOT NULL"),
    ):
        op.create_index(
            name,
            "return_syncs",
            ["account_id"],
            unique=True,
            schema="pack_v2",
            postgresql_where=sa.text("status IN ('queued','running','retrying') AND " + predicate),
        )


def downgrade():
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS(SELECT 1 FROM pack_v2.return_syncs WHERE day IS NOT NULL)")
    ):
        raise RuntimeError("Return day history exists; retain schema 0029_return_day")
    op.drop_index("uq_return_syncs_day", table_name="return_syncs", schema="pack_v2")
    op.drop_index("uq_return_syncs_active", table_name="return_syncs", schema="pack_v2")
    op.create_index(
        "uq_return_syncs_active",
        "return_syncs",
        ["account_id"],
        unique=True,
        schema="pack_v2",
        postgresql_where=sa.text("status IN ('queued','running','retrying')"),
    )
    op.drop_column("return_syncs", "day", schema="pack_v2")
