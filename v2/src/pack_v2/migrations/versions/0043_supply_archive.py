"""Local archive for replenishment, independent of warehouse status."""

import sqlalchemy as sa
from alembic import op

revision = "0043_supply_archive"
down_revision = "0042_stock_norms"
branch_labels = depends_on = None


def upgrade():
    op.create_table("supply_archive", sa.Column("target", sa.Uuid, primary_key=True), schema="pack_v2")


def downgrade():
    op.drop_table("supply_archive", schema="pack_v2")
