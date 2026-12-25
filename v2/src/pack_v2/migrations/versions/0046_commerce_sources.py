"""Separate CommerceML identities and pending uploads by connection."""

import sqlalchemy as sa
from alembic import op

revision = "0046_commerce_sources"
down_revision = "0045_showcases"
branch_labels = depends_on = None
schema = "pack_v2"


def upgrade():
    for table in ("commerce_items", "commerce_blocks"):
        op.add_column(
            table, sa.Column("source_id", sa.Integer, nullable=False, server_default="1"), schema=schema
        )
    op.add_column(
        "commerce_items",
        sa.Column("present", sa.Boolean, nullable=False, server_default=sa.true()),
        schema=schema,
    )
    # Preserve absence already established by a completed single-base snapshot.
    op.execute("""
        UPDATE pack_v2.commerce_items AS item SET present = false
        WHERE EXISTS (
            SELECT 1 FROM pack_v2.supply_archive AS archived
            WHERE archived.automatic AND archived.target = coalesce(
                item.product_id,
                (SELECT o.product_id FROM pack_v2.offers AS o WHERE o.id = item.offer_id),
                item.offer_id
            )
        )
    """)
    op.drop_constraint("pk_commerce_items", "commerce_items", schema=schema, type_="primary")
    op.create_primary_key("pk_commerce_items", "commerce_items", ["source_id", "external_id"], schema=schema)


def downgrade():
    for table in ("commerce_settings", "commerce_items", "commerce_blocks"):
        col = "id" if table == "commerce_settings" else "source_id"
        if op.get_bind().scalar(sa.text(f"SELECT 1 FROM pack_v2.{table} WHERE {col} <> 1 LIMIT 1")):
            raise RuntimeError("Cannot discard additional CommerceML sources")
    op.drop_constraint("pk_commerce_items", "commerce_items", schema=schema, type_="primary")
    op.create_primary_key("pk_commerce_items", "commerce_items", ["external_id"], schema=schema)
    op.drop_column("commerce_items", "present", schema=schema)
    for table in ("commerce_items", "commerce_blocks"):
        op.drop_column(table, "source_id", schema=schema)
