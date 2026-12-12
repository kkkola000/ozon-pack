"""Durable bulk operations, separate from physical assembly sessions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0020_operations"
down_revision = "0019_documents"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "order_operations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("pack_v2.users.id"), nullable=False),
        sa.Column("account_id", sa.Uuid(), sa.ForeignKey("pack_v2.marketplace_accounts.id"), nullable=False),
        sa.Column("shipment_id", sa.Uuid(), sa.ForeignKey("pack_v2.shipments.id"), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("credential_revision", sa.Integer(), nullable=False),
        sa.Column("source_revision", sa.Integer(), nullable=False),
        sa.Column("basis", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("pack_v2.jobs.id"), nullable=False, unique=True),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("error", sa.String(500)),
        sa.CheckConstraint(
            "action IN ('ready','dispatch','labels','reset')", name="ck_order_operations_action"
        ),
        sa.CheckConstraint(
            "status IN ('queued','checking','uncertain','succeeded','failed','stale')",
            name="ck_order_operations_status",
        ),
        schema="pack_v2",
    )
    op.create_index(
        "uq_order_operation_pending",
        "order_operations",
        ["shipment_id"],
        unique=True,
        schema="pack_v2",
        postgresql_where=sa.text("status IN ('queued','checking','uncertain')"),
    )
    op.create_table(
        "order_operation_commands",
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("pack_v2.users.id"), primary_key=True),
        sa.Column("command_id", sa.Uuid(), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("operations", pg.JSONB(), nullable=False),
        schema="pack_v2",
    )


def downgrade():
    op.drop_table("order_operation_commands", schema="pack_v2")
    op.drop_table("order_operations", schema="pack_v2")
