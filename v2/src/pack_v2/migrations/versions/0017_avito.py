"""Avito original label tasks and independent printer profiles."""

import sqlalchemy as sa
from alembic import op

revision = "0017_avito"
down_revision = "0016_catalog_workspace"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column(
        "shipment_labels", "task_id", type_=sa.String(128), existing_type=sa.String(32), schema="pack_v2"
    )
    op.drop_constraint("ck_print_jobs_kind", "print_jobs", schema="pack_v2")
    op.create_check_constraint(
        "kind",
        "print_jobs",
        "kind IN ('ozon:label','yandex:label','avito:label','marking:duplicate')",
        schema="pack_v2",
    )
    op.execute(
        sa.text("""UPDATE pack_v2.print_settings SET profiles = profiles ||
        '[{"kind":"avito:label","size":"100x150","printer":"","orientation":"","width": 100,"height": 150,"gap": 0,"x": 0,"y": 0}]'::jsonb
        WHERE NOT profiles @> '[{"kind":"avito:label"}]'::jsonb""")
    )


def downgrade():
    # Audit print jobs and long task IDs must be retained; refuse a destructive rollback.
    bind = op.get_bind()
    if bind.scalar(
        sa.text("SELECT EXISTS(SELECT 1 FROM pack_v2.print_jobs WHERE kind='avito:label')")
    ) or bind.scalar(
        sa.text("SELECT EXISTS(SELECT 1 FROM pack_v2.shipment_labels WHERE length(task_id)>32)")
    ):
        raise RuntimeError("Avito document history exists; retain schema 0017_avito")
    op.execute(
        sa.text("""UPDATE pack_v2.print_settings SET profiles =
        (SELECT coalesce(jsonb_agg(value), '[]'::jsonb) FROM jsonb_array_elements(profiles) WHERE value->>'kind' <> 'avito:label')""")
    )
    op.drop_constraint("ck_print_jobs_kind", "print_jobs", schema="pack_v2")
    op.create_check_constraint(
        "kind", "print_jobs", "kind IN ('ozon:label','yandex:label','marking:duplicate')", schema="pack_v2"
    )
    op.alter_column(
        "shipment_labels", "task_id", type_=sa.String(32), existing_type=sa.String(128), schema="pack_v2"
    )
