"""Monthly financial reports and their staff permission."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0032_economics_reports"
down_revision = "0031_yandex_market_sku"
branch_labels = None
depends_on = None

PREVIOUS_SECTIONS = "'pack','orders','returns','products','reports','logs','stickers'"


def _set_sections(sections):
    op.drop_constraint(op.f("ck_user_sections_section"), "user_sections", schema="pack_v2", type_="check")
    op.create_check_constraint(
        op.f("ck_user_sections_section"), "user_sections", f"section IN ({sections})", schema="pack_v2"
    )


def upgrade():
    _set_sections(PREVIOUS_SECTIONS + ",'economics','economics_edit'")
    op.create_table(
        "economics_reports",
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("month", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rows", JSONB(), nullable=False, server_default="[]"),
        sa.CheckConstraint(
            "year BETWEEN 2000 AND 2100 AND month BETWEEN 1 AND 12", name=op.f("ck_economics_reports_period")
        ),
        sa.CheckConstraint("revision >= 0", name=op.f("ck_economics_reports_revision")),
        sa.PrimaryKeyConstraint("year", "month", name=op.f("pk_economics_reports")),
        schema="pack_v2",
    )


def downgrade():
    op.drop_table("economics_reports", schema="pack_v2")
    op.execute("DELETE FROM pack_v2.user_sections WHERE section IN ('economics', 'economics_edit')")
    _set_sections(PREVIOUS_SECTIONS)
