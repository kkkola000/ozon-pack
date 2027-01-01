"""Permission templates are copied when a staff member is created."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0051_staff_rights"
down_revision = "0050_select_rates"
branch_labels = depends_on = None
OLD = "'pack','orders','returns','products','reports','logs','stickers','economics','economics_edit','mark_reveal','mark_reprint'"


def _sections(values):
    name = op.f("ck_user_sections_section")
    op.drop_constraint(name, "user_sections", schema="pack_v2", type_="check")
    op.create_check_constraint(name, "user_sections", f"section IN ({values})", schema="pack_v2")


def upgrade():
    _sections(OLD + ",'purchase_cost','export'")
    op.add_column(
        "sessions",
        sa.Column("channel", sa.String(12), nullable=False, server_default="unknown"),
        schema="pack_v2",
    )
    op.create_table(
        "staff_templates",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("title", sa.String(80), nullable=False),
        sa.Column("normalized", sa.String(160), nullable=False, unique=True),
        sa.Column("sections", JSONB, nullable=False),
        sa.Column("revision", sa.Integer, server_default="0", nullable=False),
        schema="pack_v2",
    )


def downgrade():
    op.drop_column("sessions", "channel", schema="pack_v2")
    op.drop_table("staff_templates", schema="pack_v2")
    op.execute("DELETE FROM pack_v2.user_sections WHERE section IN ('purchase_cost','export')")
    _sections(OLD)
