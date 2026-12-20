"""Stock targets shared across supplier offers."""

import sqlalchemy as sa
from alembic import op

revision = "0042_stock_norms"
down_revision = "0041_suppliers"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "stock_norms",
        sa.Column("target", sa.Uuid, primary_key=True),
        sa.Column(
            "quantity",
            sa.Integer,
            sa.CheckConstraint("quantity >= 0", name="nonnegative_norm"),
            nullable=False,
        ),
        schema="pack_v2",
    )


def downgrade():
    op.drop_table("stock_norms", schema="pack_v2")
