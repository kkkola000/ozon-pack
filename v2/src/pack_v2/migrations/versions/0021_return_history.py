"""Acts can be voided without erasing marking release evidence."""

import sqlalchemy as sa
from alembic import op

revision = "0021_return_history"
down_revision = "0020_operations"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("return_acts", sa.Column("voided_at", sa.DateTime(timezone=True)), schema="pack_v2")


def downgrade():
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS(SELECT 1 FROM pack_v2.return_acts WHERE voided_at IS NOT NULL)")
    ):
        raise RuntimeError("Voided act history exists; retain schema 0021_return_history")
    op.drop_column("return_acts", "voided_at", schema="pack_v2")
