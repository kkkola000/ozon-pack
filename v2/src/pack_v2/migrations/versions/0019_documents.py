"""Provider label formats are independent of printer paper and automatic dispatch."""

import sqlalchemy as sa
from alembic import op

revision = "0019_documents"
down_revision = "0018_parity"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "document_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ozon_size", sa.String(8), nullable=False, server_default="small"),
        sa.Column("yandex_format", sa.String(24), nullable=False, server_default="A7"),
        sa.CheckConstraint(
            "id = 1 AND ozon_size IN ('small','big') AND yandex_format IN ('A7','A9','A9_HORIZONTALLY','A4')",
            name="ck_document_settings_formats",
        ),
        schema="pack_v2",
    )
    op.add_column("shipment_labels", sa.Column("native_format", sa.String(24)), schema="pack_v2")
    op.add_column(
        "print_settings",
        sa.Column("automatic_printing", sa.Boolean(), nullable=False, server_default=sa.true()),
        schema="pack_v2",
    )


def downgrade():
    op.drop_column("print_settings", "automatic_printing", schema="pack_v2")
    op.drop_column("shipment_labels", "native_format", schema="pack_v2")
    op.drop_table("document_settings", schema="pack_v2")
