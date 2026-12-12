"""Configurable Ozon return classification and the original panel PDF limit."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0023_return_settings"
down_revision = "0022_legacy_import"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "return_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("received_days", sa.Integer(), nullable=False, server_default="7"),
        sa.Column("pickup_statuses", pg.JSONB(), nullable=False, server_default='["ArrivedAtReturnPlace"]'),
        sa.Column("received_statuses", pg.JSONB(), nullable=False, server_default='["ReceivedBySeller"]'),
        sa.CheckConstraint(
            "id = 1 AND revision >= 0 AND received_days BETWEEN 1 AND 365",
            name="ck_return_settings_configuration",
        ),
        schema="pack_v2",
    )
    op.drop_constraint("ck_shipment_labels_byte_count", "shipment_labels", schema="pack_v2")
    op.create_check_constraint(
        "byte_count",
        "shipment_labels",
        "byte_count IS NULL OR byte_count BETWEEN 1 AND 20971520",
        schema="pack_v2",
    )


def downgrade():
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS(SELECT 1 FROM pack_v2.shipment_labels WHERE byte_count > 8388608)")
    ):
        raise RuntimeError("Large PDF history exists; retain schema 0023_return_settings")
    op.drop_constraint("ck_shipment_labels_byte_count", "shipment_labels", schema="pack_v2")
    op.create_check_constraint(
        "byte_count",
        "shipment_labels",
        "byte_count IS NULL OR byte_count BETWEEN 1 AND 8388608",
        schema="pack_v2",
    )
    op.drop_table("return_settings", schema="pack_v2")
