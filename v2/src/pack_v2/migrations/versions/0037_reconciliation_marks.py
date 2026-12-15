"""Keep manual reconciliation statuses separate from Ozon and Excel records."""

import sqlalchemy as sa
from alembic import op

revision = "0037_reconciliation_marks"
down_revision = "0036_reconciliation"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "reconciliation_marks",
        sa.Column(
            "account_id", sa.Uuid(), sa.ForeignKey("pack_v2.marketplace_accounts.id"), primary_key=True
        ),
        sa.Column("number", sa.String(256), primary_key=True),
        sa.Column("sku", sa.String(64), primary_key=True),
        sa.Column("kind", sa.String(6), primary_key=True),
        sa.Column("label", sa.String(60), nullable=False),
        sa.Column("color", sa.String(5), nullable=False),
        sa.Column("version", sa.Uuid(), nullable=False),
        sa.CheckConstraint("kind IN ('sale', 'return')", name="kind"),
        sa.CheckConstraint("color IN ('green', 'blue', 'red')", name="color"),
        schema="pack_v2",
    )
    employee = "NULLIF(current_setting('pack_v2.employee', true), '')::uuid"
    allowed = f"({employee} IS NULL OR account_id IN (SELECT account_id FROM pack_v2.user_accounts WHERE user_id = {employee}))"
    op.execute("ALTER TABLE pack_v2.reconciliation_marks ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE pack_v2.reconciliation_marks FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY employee_accounts ON pack_v2.reconciliation_marks USING {allowed} WITH CHECK {allowed}"
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM pack_v2.reconciliation_marks)")):
        raise RuntimeError("Downgrade would discard manual reconciliation statuses.")
    op.drop_table("reconciliation_marks", schema="pack_v2")
