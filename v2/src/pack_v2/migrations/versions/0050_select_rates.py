"""Select commission rates per Ozon cabinet."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0050_select_rates"
down_revision = "0049_ozon_prices"
branch_labels = depends_on = None


def upgrade():
    op.create_table(
        "ozon_select_rates",
        sa.Column("account_id", sa.Uuid, sa.ForeignKey("pack_v2.marketplace_accounts.id"), primary_key=True),
        sa.Column("rows", JSONB, nullable=False),
        sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False),
        schema="pack_v2",
    )
    employee = "NULLIF(current_setting('pack_v2.employee', true), '')::uuid"
    allowed = f"({employee} IS NULL OR account_id IN (SELECT account_id FROM pack_v2.user_accounts WHERE user_id = {employee}))"
    op.execute("ALTER TABLE pack_v2.ozon_select_rates ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE pack_v2.ozon_select_rates FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY employee_accounts ON pack_v2.ozon_select_rates USING {allowed} WITH CHECK {allowed}"
    )


def downgrade():
    op.drop_table("ozon_select_rates", schema="pack_v2")
