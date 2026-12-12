"""Separate acknowledged writes, temporary validation failure and local-only data."""

import sqlalchemy as sa
from alembic import op

revision = "0018_parity"
down_revision = "0017_avito"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "assembly_sessions",
        sa.Column("finish_requested", sa.Boolean(), nullable=False, server_default=sa.true()),
        schema="pack_v2",
    )
    op.add_column(
        "assembly_sessions", sa.Column("sticker_verified_at", sa.DateTime(timezone=True)), schema="pack_v2"
    )
    op.add_column(
        "instance_submissions", sa.Column("set_acknowledged_at", sa.DateTime(timezone=True)), schema="pack_v2"
    )
    op.drop_constraint("ck_instance_submissions_status", "instance_submissions", schema="pack_v2")
    op.create_check_constraint(
        "status",
        "instance_submissions",
        "status IN ('prepared','checking','accepted','rejected','uncertain','stale','retryable','not_recorded')",
        schema="pack_v2",
    )


def downgrade():
    bind = op.get_bind()
    if bind.scalar(
        sa.text(
            "SELECT EXISTS(SELECT 1 FROM pack_v2.instance_submissions WHERE status IN ('retryable','not_recorded'))"
        )
    ):
        raise RuntimeError("Local-only/retryable history exists; retain schema 0018_parity")
    op.drop_constraint("ck_instance_submissions_status", "instance_submissions", schema="pack_v2")
    op.create_check_constraint(
        "status",
        "instance_submissions",
        "status IN ('prepared','checking','accepted','rejected','uncertain','stale')",
        schema="pack_v2",
    )
    op.drop_column("instance_submissions", "set_acknowledged_at", schema="pack_v2")
    op.drop_column("assembly_sessions", "sticker_verified_at", schema="pack_v2")
    op.drop_column("assembly_sessions", "finish_requested", schema="pack_v2")
