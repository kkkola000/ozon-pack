"""Recover manual replenishment archive flags left on linked or merged cards."""

from alembic import op

revision = "0048_manual_archive"
down_revision = "0047_auto_match"
branch_labels = depends_on = None


def upgrade():
    # Follow explicit links only. UNION stops cycles, and only terminal products qualify.
    op.execute("""
        WITH RECURSIVE links(origin, target) AS (
            SELECT a.target, coalesce(o.product_id, p.merged_into_id)
            FROM pack_v2.supply_archive a
            LEFT JOIN pack_v2.offers o ON o.id = a.target
            LEFT JOIN pack_v2.products p ON p.id = a.target
            WHERE NOT a.automatic AND coalesce(o.product_id, p.merged_into_id) IS NOT NULL
            UNION
            SELECT l.origin, p.merged_into_id
            FROM links l JOIN pack_v2.products p ON p.id = l.target
            WHERE p.merged_into_id IS NOT NULL
        ), resolved AS (
            SELECT l.* FROM links l JOIN pack_v2.products p ON p.id = l.target
            WHERE p.merged_into_id IS NULL
        ), moved AS (
            DELETE FROM pack_v2.supply_archive a USING resolved r
            WHERE a.target = r.origin RETURNING r.target
        )
        INSERT INTO pack_v2.supply_archive (target, automatic)
        SELECT DISTINCT target, false FROM moved
        ON CONFLICT (target) DO UPDATE SET automatic = false
    """)


def downgrade():
    # The previous schema supports the corrected targets.
    pass
