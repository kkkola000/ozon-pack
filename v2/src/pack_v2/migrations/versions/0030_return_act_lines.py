"""Keep voided act lines while allowing a replacement act for the same return."""

import sqlalchemy as sa
from alembic import op

revision = "0030_return_act_lines"
down_revision = "0029_return_day"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_constraint(
        "uq_return_act_lines_return_id_source_line_id",
        "return_act_lines",
        schema="pack_v2",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_return_act_lines_act_id_return_id_source_line_id",
        "return_act_lines",
        ["act_id", "return_id", "source_line_id"],
        schema="pack_v2",
    )


def downgrade():
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS(SELECT 1 FROM pack_v2.return_act_lines "
            "GROUP BY return_id, source_line_id HAVING count(*) > 1)"
        )
    ):
        raise RuntimeError("Replacement act history exists; retain schema 0030_return_act_lines")
    op.drop_constraint(
        "uq_return_act_lines_act_id_return_id_source_line_id",
        "return_act_lines",
        schema="pack_v2",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_return_act_lines_return_id_source_line_id",
        "return_act_lines",
        ["return_id", "source_line_id"],
        schema="pack_v2",
    )
