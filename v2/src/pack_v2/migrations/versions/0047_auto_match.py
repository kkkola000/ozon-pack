"""Schedule exact matching and remember explicit card detachments."""

import sqlalchemy as sa
from alembic import op

revision = "0047_auto_match"
down_revision = "0046_commerce_sources"
branch_labels = depends_on = None
schema = "pack_v2"


def upgrade():
    op.add_column(
        "offers",
        sa.Column("auto_match_disabled", sa.Boolean, server_default=sa.false(), nullable=False),
        schema=schema,
    )
    pending = op.create_table(
        "catalog_match_pending",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        schema=schema,
    )
    op.bulk_insert(pending, [{"id": 1}])


def downgrade():
    op.drop_table("catalog_match_pending", schema=schema)
    op.drop_column("offers", "auto_match_disabled", schema=schema)
