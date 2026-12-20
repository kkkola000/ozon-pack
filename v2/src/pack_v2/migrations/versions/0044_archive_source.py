"""Keep existing manual replenishment archive entries pinned."""

import sqlalchemy as sa
from alembic import op

revision = "0044_archive_source"
down_revision = "0043_supply_archive"
branch_labels = depends_on = None


def upgrade():
    op.add_column(
        "supply_archive",
        sa.Column("automatic", sa.Boolean, nullable=False, server_default=sa.false()),
        schema="pack_v2",
    )


def downgrade():
    op.drop_column("supply_archive", "automatic", schema="pack_v2")
