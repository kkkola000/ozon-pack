"""Public replenishment showcases."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0045_showcases"
down_revision = "0044_archive_source"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "showcases",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("title", sa.String, nullable=False),
        sa.Column("config", JSONB, nullable=False),
        sa.Column("pin_hash", sa.String, nullable=False),
        sa.Column("failures", sa.Integer, nullable=False),
        sa.Column("retry_at", sa.Integer, nullable=False),
        schema="pack_v2",
    )


def downgrade():
    op.drop_table("showcases", schema="pack_v2")
